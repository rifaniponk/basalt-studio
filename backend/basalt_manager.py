"""Manage the local Basalt inference server process, model discovery, and health polling."""
from __future__ import annotations

import collections
import os
import re
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from backend.config import SettingsStore

_PART_RE = re.compile(r"-\d{5}-of-\d{5}\.basalt$", re.IGNORECASE)
_FIRST_PART_RE = re.compile(r"-00001-of-\d{5}\.basalt$", re.IGNORECASE)


class BasaltManager:
    def __init__(self, settings_store: SettingsStore) -> None:
        self.settings_store = settings_store
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._started_model: str = ""
        self._started_cmd: list[str] = []
        self._started_at: float | None = None
        self._logs: collections.deque[dict[str, Any]] = collections.deque(maxlen=1000)
        self._log_seq: int = 0

    def _append_log(self, stream: str, line: str) -> None:
        with self._lock:
            self._log_seq += 1
            self._logs.append({
                "seq": self._log_seq,
                "ts": time.time(),
                "stream": stream,
                "line": line.rstrip("\r\n"),
            })

    def get_logs(self, since_seq: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            return [entry for entry in self._logs if entry["seq"] > since_seq]

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def bind_host(self) -> str:
        s = self.settings_store.get()
        return str(s.get("host") or "127.0.0.1").strip()

    def base_url(self) -> str:
        s = self.settings_store.get()
        host = self.bind_host()
        client_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
        port = int(s.get("port") or 9191)
        return f"http://{client_host}:{port}"

    @staticmethod
    def detect_lan_ip() -> str:
        """Best-effort local IPv4 address for WSL2 / LAN clients (sends no packets)."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("10.255.255.255", 1))
                ip = s.getsockname()[0]
                if ip and not ip.startswith(("127.", "169.254.", "0.")):
                    return ip
        except OSError:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ip and not ip.startswith(("127.", "169.254.", "0.")):
                    return ip
        except OSError:
            pass
        return ""

    def auth_headers(self) -> dict[str, str]:
        key = self.settings_store.read_api_key()
        if key:
            return {"Authorization": f"Bearer {key}"}
        return {}

    def is_managed_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _recommend_kv_for_model(self, filename: str) -> str:
        name = filename.lower()
        if any(k in name for k in ("deepseek", "gemma", "hy4", "ernie", "mistral", "inkling")):
            return "fp8"
        if any(k in name for k in ("qwen", "muse")):
            return "int8"
        return ""

    def discover_local_models(self) -> list[dict[str, Any]]:
        """Scan configured model directories for .basalt model packs."""
        s = self.settings_store.get()
        dirs = list(s.get("models_dirs") or [])
        selected = s.get("selected_model_path") or ""
        if selected:
            parent = str(Path(selected).parent)
            if parent and parent not in dirs:
                dirs.append(parent)

        found: list[dict[str, Any]] = []
        seen_paths: set[str] = set()

        for d in dirs:
            dp = Path(d)
            if not dp.is_dir():
                continue
            try:
                candidates = sorted(dp.rglob("*.basalt"))
            except Exception:
                continue
            for p in candidates:
                # For multi-part packs, show only part 1
                if _PART_RE.search(p.name) and not _FIRST_PART_RE.search(p.name):
                    continue
                norm = str(p.resolve())
                if norm.lower() in seen_paths:
                    continue
                seen_paths.add(norm.lower())
                try:
                    size_bytes = p.stat().st_size
                except Exception:
                    size_bytes = 0
                found.append({
                    "name": p.stem,
                    "filename": p.name,
                    "path": norm,
                    "dir": str(p.parent),
                    "size_gib": round(size_bytes / (1024 ** 3), 2),
                })
        return found

    def _reader_thread(self, stream_obj, stream_name: str) -> None:
        try:
            for line in iter(stream_obj.readline, ""):
                if not line:
                    break
                self._append_log(stream_name, line)
        except Exception:
            pass
        finally:
            try:
                stream_obj.close()
            except Exception:
                pass

    def start(self, model_path: str | None = None, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start (or restart with a new model) the Basalt server process."""
        s = self.settings_store.get()
        if overrides:
            s.update({k: v for k, v in overrides.items() if v is not None})

        basalt_bin = Path(s["basalt_bin"])
        if not basalt_bin.is_file():
            raise FileNotFoundError(f"Basalt binary not found at: {basalt_bin}")

        target_model = model_path or s.get("selected_model_path") or ""
        if not target_model:
            models = self.discover_local_models()
            if not models:
                raise FileNotFoundError("No .basalt model files found. Add a model folder in Settings.")
            target_model = models[0]["path"]

        model_file = Path(target_model)
        if not model_file.is_file():
            raise FileNotFoundError(f"Model file not found at: {model_file}")

        # Save chosen model as current default
        self.settings_store.update({"selected_model_path": str(model_file.resolve())})

        # Stop any previously managed instance first
        if self.is_managed_running():
            self.stop()
            time.sleep(0.5)

        host = str(s.get("host") or "127.0.0.1")
        port = int(s.get("port") or 9191)
        kv = str(s.get("kv") or "").strip()
        if kv.lower() == "auto":
            kv = self._recommend_kv_for_model(model_file.name)
        elif kv.lower() == "int8" and any(k in model_file.name.lower() for k in ("deepseek", "gemma", "hy4", "ernie")):
            self._append_log("system", f"Auto-switching --kv int8 -> fp8 for {model_file.name} (architecture uses fp8/fp16)")
            kv = "fp8"
        max_context = int(s.get("max_context") or 0)
        vision = str(s.get("vision") or "").strip()
        api_key_file = str(s.get("api_key_file") or "").strip()
        extra_args = str(s.get("extra_args") or "").strip()

        cmd = [
            str(basalt_bin),
            "serve",
            str(model_file.resolve()),
            "--host",
            host,
            "--port",
            str(port),
        ]
        if kv:
            cmd += ["--kv", kv]
        if max_context > 0:
            cmd += ["--max-context", str(max_context)]
        if api_key_file and Path(api_key_file).is_file():
            cmd += ["--api-key-file", api_key_file]
        elif host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(
                f"Basalt requires an API key file when binding to {host}. "
                "Set an API Key File in Settings before enabling WSL/LAN access."
            )
        if vision and vision.lower() != "off":
            cmd += ["--vision", vision]
        if extra_args:
            cmd += shlex.split(extra_args, posix=False)

        cwd = s.get("basalt_root") or str(basalt_bin.parent.parent)
        if not Path(cwd).is_dir():
            cwd = str(basalt_bin.parent)

        self._append_log("system", f"Launching: {' '.join(cmd)}")

        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP

        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )

        with self._lock:
            self._proc = proc
            self._started_model = str(model_file.resolve())
            self._started_cmd = cmd
            self._started_at = time.time()

        threading.Thread(target=self._reader_thread, args=(proc.stdout, "stdout"), daemon=True).start()
        threading.Thread(target=self._reader_thread, args=(proc.stderr, "stderr"), daemon=True).start()

        return {
            "ok": True,
            "pid": proc.pid,
            "model": self._started_model,
            "cmd": cmd,
        }

    def stop(self) -> dict[str, Any]:
        """Stop the managed Basalt server process tree cleanly."""
        with self._lock:
            proc = self._proc
            self._proc = None
            self._started_model = ""
            self._started_at = None

        if proc is None:
            return {"ok": True, "stopped": False, "reason": "Not managed by Basalt Studio"}

        pid = proc.pid
        self._append_log("system", f"Stopping Basalt process tree (PID {pid})...")
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            else:
                proc.terminate()
                proc.wait(timeout=5)
        except Exception as exc:
            self._append_log("stderr", f"Stop warning: {exc}")
            try:
                proc.kill()
            except Exception:
                pass
        self._append_log("system", "Basalt server stopped.")
        return {"ok": True, "stopped": True, "pid": pid}

    def run_doctor(self) -> dict[str, Any]:
        s = self.settings_store.get()
        basalt_bin = Path(s["basalt_bin"])
        if not basalt_bin.is_file():
            return {"ok": False, "output": f"Binary not found: {basalt_bin}", "exit_code": 1}
        cwd = s.get("basalt_root") or str(basalt_bin.parent.parent)
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            res = subprocess.run(
                [str(basalt_bin), "doctor"],
                cwd=cwd if Path(cwd).is_dir() else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=creationflags,
            )
            out = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
            return {"ok": res.returncode == 0, "output": out.strip(), "exit_code": res.returncode}
        except Exception as exc:
            return {"ok": False, "output": str(exc), "exit_code": 1}

    async def probe_status(self) -> dict[str, Any]:
        """Query Basalt HTTP endpoints + local process state + discovered models."""
        url = self.base_url()
        headers = self.auth_headers()
        managed_running = self.is_managed_running()
        with self._lock:
            pid = self._proc.pid if (self._proc and self._proc.poll() is None) else None
            exit_code = self._proc.poll() if self._proc is not None else None
            started_model = self._started_model

        online = False
        health: dict[str, Any] = {}
        models_api: list[dict[str, Any]] = []
        metrics: dict[str, Any] = {}
        error_msg = ""

        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=0.5, read=1.5, write=1.0, pool=1.0)) as client:
            try:
                r = await client.get(f"{url}/health", headers=headers)
                if r.status_code in (200, 503):
                    online = True
                    try:
                        health = r.json()
                    except Exception:
                        health = {"raw": r.text}
            except Exception as exc:
                error_msg = str(exc)

            if online:
                try:
                    rm = await client.get(f"{url}/v1/models", headers=headers)
                    if rm.status_code == 200:
                        data = rm.json()
                        models_api = data.get("data", []) if isinstance(data, dict) else []
                except Exception:
                    pass
                try:
                    rmet = await client.get(f"{url}/metrics", headers=headers)
                    if rmet.status_code == 200 and "application/json" in rmet.headers.get("content-type", ""):
                        metrics = rmet.json()
                except Exception:
                    pass

        # Determine high-level state
        state = "offline"
        load_percent = None
        active_model = ""
        if online:
            raw_status = str(health.get("status") or "").lower()
            load_info = health.get("load") if isinstance(health.get("load"), dict) else {}
            if isinstance(load_info.get("percent"), (int, float)):
                load_percent = load_info["percent"]
            if raw_status in ("loading", "starting") or (load_percent is not None and load_percent < 100 and raw_status != "ok"):
                state = "loading"
            elif raw_status in ("sleeping", "paused"):
                state = raw_status
            else:
                state = "ready"
            if models_api:
                loaded_one = next((m for m in models_api if m.get("status") == "loaded"), None)
                active_model = (loaded_one or models_api[0]).get("id", "")
            elif health.get("model"):
                active_model = str(health["model"])
        elif managed_running:
            state = "starting"

        local_models = self.discover_local_models()
        telemetry = self._extract_telemetry(metrics, state)
        return {
            "state": state,
            "online": online,
            "managed": managed_running,
            "pid": pid,
            "exit_code": exit_code,
            "started_model": started_model,
            "active_model": active_model,
            "load_percent": load_percent,
            "base_url": url,
            "health": health,
            "api_models": models_api,
            "local_models": local_models,
            "metrics": metrics,
            "telemetry": telemetry,
            "error": "" if online else error_msg,
        }

    @staticmethod
    def _extract_telemetry(metrics: dict[str, Any], state: str) -> dict[str, Any]:
        """Extract live and recent decode/prefill speeds matching Basalt's console hero logic."""
        live = metrics.get("live") if isinstance(metrics.get("live"), dict) else {}
        reqs = metrics.get("requests") if isinstance(metrics.get("requests"), list) else []
        best = metrics.get("best") if isinstance(metrics.get("best"), dict) else {}

        live_state = str(live.get("state") or state or "offline").lower()
        generating = live_state == "generating"
        reading = live_state == "reading"

        # Decode speed (live tok/s while generating, else last finished request)
        live_dec_val = live.get("tok_s")
        decode_live = bool(generating and isinstance(live_dec_val, (int, float)) and live_dec_val > 0)
        last_dec = None
        for r in reqs:
            if isinstance(r, dict) and isinstance(r.get("decode_tok_s"), (int, float)) and r["decode_tok_s"] > 0:
                last_dec = float(r["decode_tok_s"])
                break
        decode_tok_s = round(float(live_dec_val), 1) if decode_live else (round(last_dec, 1) if last_dec is not None else None)

        # Prefill speed (live prefill_tok_s_mean while reading, else last finished request with real read)
        live_pre_val = live.get("prefill_tok_s_mean")
        prefill_live = bool(reading and isinstance(live_pre_val, (int, float)) and live_pre_val > 0)
        last_pre = None
        for r in reqs:
            if not isinstance(r, dict):
                continue
            if isinstance(r.get("prefill_tok_s"), (int, float)) and r["prefill_tok_s"] > 0:
                last_pre = float(r["prefill_tok_s"])
                break
            if isinstance(r.get("prompt_tok_s"), (int, float)) and r["prompt_tok_s"] > 0:
                last_pre = float(r["prompt_tok_s"])
                break
            pt = r.get("prompt_tokens")
            pms = r.get("prompt_ms")
            reused = r.get("reused") or 0
            if isinstance(pt, (int, float)) and isinstance(pms, (int, float)) and pms > 0:
                read_toks = max(0.0, float(pt) - float(reused))
                if read_toks >= 8:
                    last_pre = read_toks / (float(pms) / 1000.0)
                    break
        prefill_tok_s = round(float(live_pre_val), 1) if prefill_live else (round(last_pre, 1) if last_pre is not None else None)

        slots = live.get("slots") if isinstance(live.get("slots"), dict) else {}
        kv = live.get("kv") if isinstance(live.get("kv"), dict) else {}
        best_dec = (best.get("decode") or {}).get("tok_s") if isinstance(best.get("decode"), dict) else None
        best_pre = (best.get("prefill") or {}).get("tok_s") if isinstance(best.get("prefill"), dict) else None

        return {
            "live_state": live_state,
            "decode_tok_s": decode_tok_s,
            "decode_live": decode_live,
            "prefill_tok_s": prefill_tok_s,
            "prefill_live": prefill_live,
            "best_decode_tok_s": round(float(best_dec), 1) if isinstance(best_dec, (int, float)) else None,
            "best_prefill_tok_s": round(float(best_pre), 1) if isinstance(best_pre, (int, float)) else None,
            "slots_active": slots.get("active", 0),
            "slots_total": slots.get("total", 0),
            "kv_used": kv.get("used_tokens"),
            "kv_capacity": kv.get("capacity_tokens"),
        }

    async def control_action(self, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url()}{endpoint}"
        headers = {
            **self.auth_headers(),
            "Content-Type": "application/json",
            "Origin": self.base_url(),
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(url, headers=headers, json=payload or {})
            try:
                body = r.json()
            except Exception:
                body = {"text": r.text}
            return {"ok": r.status_code < 400, "status": r.status_code, "body": body}
