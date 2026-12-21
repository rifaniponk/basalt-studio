"""FastAPI backend for Basalt Studio: chat streaming, Basalt lifecycle, local storage, and artifact preview server."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend.artifacts import extract_artifacts
from backend.basalt_manager import BasaltManager
from backend.config import DATA_DIR, FRONTEND_DIR, PREVIEWS_DIR, SettingsStore
from backend.engine_updater import EngineUpdater
from backend.model_hub import ModelHub
from backend.storage import Storage

settings_store = SettingsStore()
storage = Storage()
basalt = BasaltManager(settings_store)
model_hub = ModelHub(settings_store)
engine_updater = EngineUpdater(settings_store, basalt)

app = FastAPI(title="Basalt Studio", version="0.0.2")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Request Models ----------
class ConversationCreate(BaseModel):
    title: str = "New Chat"
    model: str = ""
    system_prompt: str | None = None


class ConversationPatch(BaseModel):
    title: str | None = None
    model: str | None = None
    system_prompt: str | None = None
    pinned: bool | None = None


class BasaltStartRequest(BaseModel):
    model_path: str | None = None
    kv: str | None = None
    max_context: int | None = None
    vision: str | None = None
    port: int | None = None
    extra_args: str | None = None


class ChatRequest(BaseModel):
    content: str = ""
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    model: str | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    system_prompt: str | None = None
    regenerate: bool = False


class ArtifactRenderRequest(BaseModel):
    conversation_id: str
    message_id: str = "manual"
    title: str = "Preview"
    kind: str = "html"
    language: str = "html"
    content: str
    artifact_id: str | None = None


class ArtifactUpdateRequest(BaseModel):
    title: str | None = None
    content: str


class DownloadStartRequest(BaseModel):
    repo_id: str
    pack_name: str
    files: list[dict[str, Any]]
    dest_dir: str | None = None


class ModelDeleteRequest(BaseModel):
    model_path: str


class EngineInstallRequest(BaseModel):
    mode: str = "prebuilt"  # prebuilt | source


# ---------- Settings ----------
@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    s = settings_store.get()
    s["data_dir"] = str(DATA_DIR)
    s["has_api_key"] = bool(settings_store.read_api_key())
    return s


@app.put("/api/settings")
def put_settings(payload: dict[str, Any]) -> dict[str, Any]:
    updated = settings_store.update(payload)
    updated["data_dir"] = str(DATA_DIR)
    updated["has_api_key"] = bool(settings_store.read_api_key())
    return updated


# ---------- Basalt Engine Lifecycle ----------
@app.get("/api/basalt/status")
async def basalt_status() -> dict[str, Any]:
    return await basalt.probe_status()


@app.get("/api/basalt/connection")
async def basalt_connection() -> dict[str, Any]:
    """Return local & WSL/LAN endpoint URLs, active model ID, and API key for connecting local AI agents."""
    import asyncio

    s = settings_store.get()
    bind_host = str(s.get("host") or "127.0.0.1").strip()
    connect_host = "127.0.0.1" if bind_host in ("0.0.0.0", "", "::") else bind_host
    port = int(s.get("port") or 9191)

    # Fast TCP check (<=150ms) so the modal opens instantaneously even when Basalt is offline
    port_open = False
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(connect_host, port), timeout=0.15)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        port_open = True
    except Exception:
        port_open = False

    st = await basalt.probe_status() if port_open else {"online": False, "state": "offline", "active_model": "", "local_models": basalt.discover_local_models()}
    base = basalt.base_url().rstrip("/")
    lan_ip = basalt.detect_lan_ip()
    exposed_lan = bind_host not in ("127.0.0.1", "localhost", "::1")
    lan_base = f"http://{lan_ip}:{port}" if lan_ip else ""

    api_key = settings_store.read_api_key()
    if s.get("api_key_override"):
        key_source = "override"
    elif api_key:
        key_source = "file"
    else:
        key_source = "none"

    active_model = st.get("active_model") or ""
    if not active_model:
        sel = s.get("selected_model_path") or ""
        if sel:
            active_model = Path(sel).stem
        elif st.get("local_models"):
            active_model = st["local_models"][0]["name"]

    return {
        "online": bool(st.get("online")),
        "state": st.get("state") or "offline",
        "bind_host": bind_host,
        "port": port,
        "exposed_lan": exposed_lan,
        "lan_ip": lan_ip,
        "base_url": base,
        "openai_base_url": f"{base}/v1",
        "anthropic_base_url": base,
        "lan_openai_base_url": f"{lan_base}/v1" if lan_base else "",
        "lan_anthropic_base_url": lan_base,
        "chat_completions_url": f"{base}/v1/chat/completions",
        "messages_url": f"{base}/v1/messages",
        "models_url": f"{base}/v1/models",
        "active_model": active_model,
        "api_key": api_key,
        "api_key_source": key_source,
        "api_key_file": s.get("api_key_file") or "",
        "max_context": int(s.get("max_context") or 0),
    }


@app.post("/api/basalt/start")
def basalt_start(req: BasaltStartRequest) -> dict[str, Any]:
    try:
        overrides = {
            k: v
            for k, v in req.model_dump().items()
            if k != "model_path" and v is not None
        }
        return basalt.start(model_path=req.model_path, overrides=overrides)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/basalt/stop")
def basalt_stop() -> dict[str, Any]:
    return basalt.stop()


@app.post("/api/basalt/sleep")
async def basalt_sleep() -> dict[str, Any]:
    return await basalt.control_action("/sleep", {})


@app.post("/api/basalt/wake")
async def basalt_wake() -> dict[str, Any]:
    return await basalt.control_action("/wake", {})


@app.post("/api/basalt/load")
async def basalt_load_model(payload: dict[str, Any]) -> dict[str, Any]:
    return await basalt.control_action("/load", payload)


@app.get("/api/basalt/logs")
def basalt_logs(since: int = Query(0, ge=0)) -> dict[str, Any]:
    return {"logs": basalt.get_logs(since_seq=since)}


@app.post("/api/basalt/logs/clear")
def basalt_logs_clear() -> dict[str, Any]:
    basalt.clear_logs()
    return {"ok": True}


@app.get("/api/basalt/doctor")
def basalt_doctor() -> dict[str, Any]:
    return basalt.run_doctor()


# ---------- Basalt Engine Version Checker & One-Click Installer/Updater ----------
@app.get("/api/engine/check")
async def engine_check(force: bool = Query(False)) -> dict[str, Any]:
    return await engine_updater.check(force=force)


@app.get("/api/engine/job")
def engine_job() -> dict[str, Any]:
    return {"job": engine_updater.get_job()}


@app.post("/api/engine/install")
def engine_install(req: EngineInstallRequest) -> dict[str, Any]:
    mode = "source" if req.mode == "source" else "prebuilt"
    return engine_updater.start_install(mode=mode)


@app.post("/api/engine/cancel")
def engine_cancel() -> dict[str, Any]:
    return engine_updater.cancel()


# ---------- Model Hub & Hugging Face Downloader ----------
@app.get("/api/hub/catalog")
def hub_catalog() -> dict[str, Any]:
    return {
        "models": model_hub.get_catalog(),
        "local_models": basalt.discover_local_models(),
        "models_dir": str(model_hub.primary_models_dir()),
    }


@app.get("/api/hub/files")
async def hub_repo_files(repo: str = Query(...)) -> dict[str, Any]:
    local_files = {m["filename"] for m in basalt.discover_local_models()}
    # Also include all .basalt parts on disk so multi-part installed checks are exact
    s = settings_store.get()
    for d in s.get("models_dirs") or []:
        dp = Path(d)
        if dp.is_dir():
            for p in dp.rglob("*.basalt"):
                local_files.add(p.name)
    try:
        return await model_hub.list_repo_packs(repo, local_filenames=local_files)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Hugging Face error: {exc}") from exc


@app.get("/api/hub/downloads")
def hub_downloads() -> dict[str, Any]:
    return {"downloads": model_hub.list_downloads()}


@app.post("/api/hub/download")
def hub_start_download(req: DownloadStartRequest) -> dict[str, Any]:
    try:
        return model_hub.start_download(
            repo_id=req.repo_id,
            pack_name=req.pack_name,
            files=req.files,
            dest_dir=req.dest_dir,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/hub/downloads/{job_id}/cancel")
def hub_cancel_download(job_id: str) -> dict[str, Any]:
    return model_hub.cancel_download(job_id)


@app.post("/api/hub/delete")
def hub_delete_model(req: ModelDeleteRequest) -> dict[str, Any]:
    try:
        return model_hub.delete_local_model(req.model_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ---------- Conversations ----------
@app.get("/api/conversations")
def list_conversations(q: str = Query("")) -> dict[str, Any]:
    return {"conversations": storage.list_conversations(query=q)}


@app.post("/api/conversations")
def create_conversation(req: ConversationCreate) -> dict[str, Any]:
    s = settings_store.get()
    sys_prompt = req.system_prompt if req.system_prompt is not None else s.get("default_system_prompt", "")
    conv = storage.create_conversation(
        title=req.title or "New Chat",
        model=req.model,
        system_prompt=sys_prompt,
    )
    return conv


@app.get("/api/conversations/{conv_id}")
def get_conversation(conv_id: str) -> dict[str, Any]:
    conv = storage.get_conversation_full(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@app.patch("/api/conversations/{conv_id}")
def patch_conversation(conv_id: str, req: ConversationPatch) -> dict[str, Any]:
    conv = storage.update_conversation(
        conv_id,
        title=req.title,
        model=req.model,
        system_prompt=req.system_prompt,
        pinned=req.pinned,
    )
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str) -> dict[str, Any]:
    storage.delete_conversation(conv_id)
    return {"ok": True}


@app.delete("/api/conversations/{conv_id}/messages/{msg_id}")
def truncate_conversation(conv_id: str, msg_id: str) -> dict[str, Any]:
    storage.delete_messages_from(conv_id, msg_id)
    conv = storage.get_conversation_full(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@app.get("/api/conversations/{conv_id}/export")
def export_conversation_md(conv_id: str) -> PlainTextResponse:
    conv = storage.get_conversation_full(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    lines = [f"# {conv['title']}", "", f"- Model: `{conv.get('model') or 'default'}`", f"- Created: {conv['created_at']}", ""]
    for m in conv["messages"]:
        role = m["role"].capitalize()
        lines.append(f"## {role}")
        if m.get("reasoning_content"):
            lines.append("<details><summary>Thinking</summary>\n")
            lines.append(m["reasoning_content"])
            lines.append("\n</details>\n")
        lines.append(m.get("content") or "")
        lines.append("")
    return PlainTextResponse("\n".join(lines), media_type="text/markdown")


# ---------- Streaming Chat ----------
def _build_openai_messages(conv: dict[str, Any], system_prompt_override: str | None) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    sys_prompt = system_prompt_override if system_prompt_override is not None else conv.get("system_prompt", "")
    if sys_prompt and sys_prompt.strip():
        messages.append({"role": "system", "content": sys_prompt.strip()})

    for m in conv.get("messages", []):
        role = m["role"]
        text = m.get("content") or ""
        atts = m.get("attachments") or []
        if role == "user" and atts:
            parts: list[dict[str, Any]] = []
            if text:
                parts.append({"type": "text", "text": text})
            for att in atts:
                data_url = att.get("data_url") or ""
                if data_url.startswith("data:image/"):
                    parts.append({"type": "image_url", "image_url": {"url": data_url}})
            messages.append({"role": "user", "content": parts if parts else text})
        else:
            messages.append({"role": role, "content": text})
    return messages


def _auto_title_from_prompt(text: str) -> str:
    clean = " ".join(text.strip().split())
    if not clean:
        return "New Chat"
    return clean[:52] + ("…" if len(clean) > 52 else "")


@app.post("/api/conversations/{conv_id}/chat")
async def chat_stream(conv_id: str, req: ChatRequest, request: Request) -> StreamingResponse:
    conv = storage.get_conversation_full(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    s = settings_store.get()

    user_msg = None
    if not req.regenerate:
        if not req.content.strip() and not req.attachments:
            raise HTTPException(status_code=400, detail="Message content is empty")
        user_msg = storage.add_message(
            conv_id,
            "user",
            req.content,
            attachments=req.attachments,
        )
        # Auto-title first user message if conversation is still "New Chat"
        if conv["title"] == "New Chat" and req.content.strip():
            storage.update_conversation(conv_id, title=_auto_title_from_prompt(req.content))
        conv = storage.get_conversation_full(conv_id)  # refresh

    if req.system_prompt is not None and req.system_prompt != conv.get("system_prompt"):
        storage.update_conversation(conv_id, system_prompt=req.system_prompt)

    openai_messages = _build_openai_messages(conv, req.system_prompt)
    assistant_msg = storage.add_message(conv_id, "assistant", "", reasoning_content="")
    assistant_id = assistant_msg["id"]

    # Determine model to send (if Basalt has an active model, prefer it when unspecified)
    chosen_model = req.model or conv.get("model") or ""
    if chosen_model and chosen_model != conv.get("model"):
        storage.update_conversation(conv_id, model=chosen_model)

    payload: dict[str, Any] = {
        "messages": openai_messages,
        "stream": True,
        "stream_options": {"include_usage": True},
        "return_progress": True,
        "temperature": req.temperature if req.temperature is not None else float(s.get("temperature", 0.7)),
        "top_p": req.top_p if req.top_p is not None else float(s.get("top_p", 0.95)),
        "max_tokens": req.max_tokens if req.max_tokens is not None else int(s.get("max_tokens", 16384)),
    }
    if chosen_model:
        payload["model"] = chosen_model

    effort = req.reasoning_effort if req.reasoning_effort is not None else str(s.get("reasoning_effort", "auto"))
    if effort and effort != "auto":
        payload["reasoning_effort"] = effort

    url = f"{basalt.base_url()}/v1/chat/completions"
    headers = {
        **basalt.auth_headers(),
        "Content-Type": "application/json",
        "x-session-id": conv_id,
    }

    async def event_gen():
        yield f"data: {json.dumps({'type': 'meta', 'user_message': user_msg, 'assistant_id': assistant_id, 'title': conv['title']})}\n\n"

        acc_content: list[str] = []
        acc_reasoning: list[str] = []
        usage: dict[str, Any] = {}
        timings: dict[str, Any] = {}
        model_used = chosen_model
        t0 = time.perf_counter()
        first_token_t: float | None = None
        token_chunks = 0

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        err_text = body.decode("utf-8", errors="replace")
                        storage.update_message(assistant_id, content=f"**Basalt Error ({resp.status_code}):**\n```\n{err_text}\n```")
                        yield f"data: {json.dumps({'type': 'error', 'message': f'HTTP {resp.status_code}: {err_text}'})}\n\n"
                        return

                    async for line in resp.aiter_lines():
                        if await request.is_disconnected():
                            break
                        if not line or line.startswith(":"):
                            continue
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except Exception:
                            continue

                        if chunk.get("model"):
                            model_used = chunk["model"]

                        if chunk.get("prompt_progress"):
                            yield f"data: {json.dumps({'type': 'prompt_progress', 'progress': chunk['prompt_progress']})}\n\n"

                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        if chunk.get("timings"):
                            timings = chunk["timings"]

                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}

                        rc = delta.get("reasoning_content")
                        if rc:
                            if first_token_t is None:
                                first_token_t = time.perf_counter()
                            token_chunks += 1
                            acc_reasoning.append(rc)
                            yield f"data: {json.dumps({'type': 'reasoning', 'delta': rc})}\n\n"

                        txt = delta.get("content")
                        if txt:
                            if first_token_t is None:
                                first_token_t = time.perf_counter()
                            token_chunks += 1
                            acc_content.append(txt)
                            yield f"data: {json.dumps({'type': 'content', 'delta': txt})}\n\n"

        except httpx.ConnectError:
            err_msg = f"Cannot connect to Basalt at {basalt.base_url()}. Start Basalt from the sidebar first."
            storage.update_message(assistant_id, content=f"**Connection Error:** {err_msg}")
            yield f"data: {json.dumps({'type': 'error', 'message': err_msg})}\n\n"
            return
        except Exception as exc:
            err_msg = f"Streaming error: {exc}"
            full_text = "".join(acc_content)
            storage.update_message(
                assistant_id,
                content=(full_text + f"\n\n*[{err_msg}]*").strip(),
                reasoning_content="".join(acc_reasoning),
            )
            yield f"data: {json.dumps({'type': 'error', 'message': err_msg})}\n\n"
            return

        elapsed = max(time.perf_counter() - t0, 0.001)
        gen_elapsed = max(time.perf_counter() - (first_token_t or t0), 0.001)
        completion_tokens = usage.get("completion_tokens") or timings.get("predicted_n") or token_chunks
        tok_s = timings.get("predicted_per_second") or round(completion_tokens / gen_elapsed, 1)

        stats = {
            "model": model_used,
            "elapsed_s": round(elapsed, 2),
            "tok_s": round(float(tok_s), 1) if tok_s else 0.0,
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": completion_tokens,
        }

        final_content = "".join(acc_content)
        final_reasoning = "".join(acc_reasoning)
        storage.update_message(
            assistant_id,
            content=final_content,
            reasoning_content=final_reasoning,
            stats=stats,
        )
        if model_used and model_used != conv.get("model"):
            storage.update_conversation(conv_id, model=model_used)

        # Auto-extract previewable artifacts and persist them locally
        extracted = extract_artifacts(final_content)
        saved_artifacts = []
        for art in extracted:
            saved = storage.save_artifact(
                conv_id,
                assistant_id,
                title=art["title"],
                kind=art["kind"],
                language=art["language"],
                content=art["content"],
            )
            saved["preview_url"] = f"/preview/{saved['id']}/"
            saved_artifacts.append(saved)

        yield f"data: {json.dumps({'type': 'done', 'assistant_id': assistant_id, 'stats': stats, 'artifacts': saved_artifacts})}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- Artifacts & Live Preview Server ----------
@app.post("/api/artifacts/render")
def render_artifact(req: ArtifactRenderRequest) -> dict[str, Any]:
    saved = storage.save_artifact(
        req.conversation_id,
        req.message_id,
        title=req.title,
        kind=req.kind,
        language=req.language,
        content=req.content,
        artifact_id=req.artifact_id,
    )
    saved["preview_url"] = f"/preview/{saved['id']}/"
    return saved


@app.get("/api/artifacts/{artifact_id}")
def get_artifact(artifact_id: str) -> dict[str, Any]:
    art = storage.get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    art["preview_url"] = f"/preview/{art['id']}/"
    return art


@app.put("/api/artifacts/{artifact_id}")
def update_artifact(artifact_id: str, req: ArtifactUpdateRequest) -> dict[str, Any]:
    art = storage.get_artifact(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    saved = storage.save_artifact(
        art["conversation_id"],
        art["message_id"],
        title=req.title or art["title"],
        kind=art["kind"],
        language=art["language"],
        content=req.content,
        artifact_id=artifact_id,
    )
    saved["preview_url"] = f"/preview/{saved['id']}/"
    return saved


@app.get("/preview/{artifact_id}/")
@app.get("/preview/{artifact_id}")
def serve_preview(artifact_id: str) -> HTMLResponse:
    index_file = PREVIEWS_DIR / artifact_id / "index.html"
    if not index_file.is_file():
        art = storage.get_artifact(artifact_id)
        if not art:
            raise HTTPException(status_code=404, detail="Preview not found")
        storage._write_preview_file(
            artifact_id,
            title=art["title"],
            kind=art["kind"],
            language=art["language"],
            content=art["content"],
        )
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


# ---------- Native Folder/File Pickers (for Settings) ----------
@app.post("/api/system/pick-file")
def pick_file(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        kind = payload.get("kind", "model")
        if kind == "dir":
            chosen = filedialog.askdirectory(title="Select Folder")
        elif kind == "exe":
            chosen = filedialog.askopenfilename(title="Select basalt.exe", filetypes=[("Executable", "*.exe"), ("All", "*.*")])
        else:
            chosen = filedialog.askopenfilename(title="Select .basalt Model", filetypes=[("Basalt Model", "*.basalt"), ("All", "*.*")])
        root.destroy()
        return {"path": chosen or ""}
    except Exception as exc:
        return {"path": "", "error": str(exc)}


@app.post("/api/system/open-data-dir")
def open_data_dir() -> dict[str, Any]:
    import os
    try:
        if os.name == "nt":
            os.startfile(str(DATA_DIR))
        return {"ok": True, "path": str(DATA_DIR)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------- Same-Origin Reverse Proxy for Built-in Basalt Dashboard ----------
_BASALT_PROXY_BRIDGE = """<base href="/basalt-ui/">
<script>
(function(){
  const PREFIX = '/basalt-ui';
  function rewrite(u) {
    if (typeof u !== 'string') return u;
    if (u.startsWith(PREFIX + '/') || u === PREFIX) return u;
    if (u.startsWith('/')) return PREFIX + u;
    return u;
  }
  const origFetch = window.fetch;
  window.fetch = function(input, init) {
    if (typeof input === 'string') return origFetch.call(this, rewrite(input), init);
    if (input instanceof Request) {
      const urlObj = new URL(input.url);
      if (urlObj.origin === location.origin && urlObj.pathname.startsWith('/') && !urlObj.pathname.startsWith(PREFIX)) {
        const nextUrl = location.origin + PREFIX + urlObj.pathname + urlObj.search;
        return origFetch.call(this, new Request(nextUrl, input), init);
      }
    }
    return origFetch.call(this, input, init);
  };
  const OrigES = window.EventSource;
  if (OrigES) {
    window.EventSource = function(url, cfg) {
      return new OrigES(rewrite(String(url)), cfg);
    };
    window.EventSource.prototype = OrigES.prototype;
  }
  const origOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url) {
    const args = Array.from(arguments);
    args[1] = rewrite(String(url));
    return origOpen.apply(this, args);
  };
})();
</script>"""

_BASALT_OFFLINE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>Basalt Dashboard — Offline</title>
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; background: #0c0d11; color: #e8ecf4; font-family: 'Segoe UI', system-ui, sans-serif; }
  .box { max-width: 420px; text-align: center; padding: 28px; background: #161922; border: 1px solid #2a3040; border-radius: 14px; }
  h2 { margin: 0 0 8px; font-size: 18px; }
  p { margin: 0 0 18px; font-size: 13px; color: #9aa3b8; line-height: 1.6; }
  button { background: linear-gradient(135deg, #6b7eff, #5768e8); color: #fff; border: none; border-radius: 9px; padding: 9px 18px; font-size: 13px; font-weight: 600; cursor: pointer; }
  button:hover { filter: brightness(1.1); }
</style>
</head>
<body>
  <div class="box">
    <h2>Basalt Server is Offline</h2>
    <p>Start the Basalt engine to view the live Basalt dashboard, expert map, decode/prefill charts, slots, and request monitor right here.</p>
    <button onclick="window.parent.postMessage({type:'basalt-studio-start-engine'}, '*')">Start Basalt Now</button>
  </div>
</body>
</html>"""

_HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-encoding",
    "content-length", "content-security-policy", "x-frame-options",
})


@app.api_route("/basalt-ui", methods=["GET"])
async def basalt_ui_redirect() -> Response:
    return Response(status_code=307, headers={"Location": "/basalt-ui/"})


@app.api_route("/basalt-ui/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_basalt_ui(subpath: str, request: Request) -> Response:
    base = basalt.base_url()
    qs = request.url.query
    target_url = f"{base}/{subpath}" + (f"?{qs}" if qs else "")

    fwd_headers: dict[str, str] = {
        **basalt.auth_headers(),
        "Origin": base,
    }
    for h in ("accept", "content-type", "last-event-id"):
        if h in request.headers:
            fwd_headers[h] = request.headers[h]

    body = await request.body() if request.method not in ("GET", "HEAD") else None

    # Stream Server-Sent Events directly without buffering
    is_sse_path = subpath.endswith("/stream") or "text/event-stream" in request.headers.get("accept", "")
    if is_sse_path:
        client = httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=None, write=10.0, pool=5.0))
        try:
            req_obj = client.build_request(request.method, target_url, headers=fwd_headers, content=body)
            upstream = await client.send(req_obj, stream=True)
        except Exception:
            await client.aclose()
            return Response(status_code=503, content="Basalt server is offline")

        resp_headers = {
            k: v for k, v in upstream.headers.items()
            if k.lower() not in _HOP_BY_HOP
        }
        resp_headers["Cache-Control"] = "no-cache"

        async def sse_iter():
            try:
                async for chunk in upstream.aiter_bytes():
                    if await request.is_disconnected():
                        break
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(
            sse_iter(),
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "text/event-stream"),
            headers=resp_headers,
        )

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=3.0, read=30.0, write=15.0, pool=5.0)) as client:
            upstream = await client.request(request.method, target_url, headers=fwd_headers, content=body)
    except Exception:
        if subpath in ("", "index.html"):
            return HTMLResponse(_BASALT_OFFLINE_HTML, status_code=200)
        return Response(status_code=503, content="Basalt server is offline")

    resp_headers = {
        k: v for k, v in upstream.headers.items()
        if k.lower() not in _HOP_BY_HOP
    }
    ct = upstream.headers.get("content-type", "")
    if "text/html" in ct.lower():
        text = upstream.text
        if re.search(r"<head[^>]*>", text, re.IGNORECASE):
            text = re.sub(r"(<head[^>]*>)", r"\1\n" + _BASALT_PROXY_BRIDGE, text, count=1, flags=re.IGNORECASE)
        else:
            text = _BASALT_PROXY_BRIDGE + "\n" + text
        return HTMLResponse(text, status_code=upstream.status_code, headers=resp_headers)

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=ct.split(";")[0] if ct else None,
        headers=resp_headers,
    )


# ---------- Static Frontend ----------
@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


app.mount("/vendor", StaticFiles(directory=str(FRONTEND_DIR / "vendor"), check_dir=False), name="vendor")
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR), check_dir=False), name="static")
