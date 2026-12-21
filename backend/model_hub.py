"""Basalt Model Hub: official catalog discovery, Hugging Face pack listing, and resumable downloads."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from backend.config import SettingsStore

_PART_RE = re.compile(r"^(?P<base>.+)-(?P<part>\d{5})-of-(?P<total>\d{5})\.basalt$", re.IGNORECASE)

# Fallback catalog if basalt_root/docs/models/models.json is unavailable
FALLBACK_CATALOG: list[dict[str, Any]] = [
    {"id": "Qwen4-35B-A3B", "name": "Qwen4 35B A3B", "type": "moe", "maxContext": 1048576, "input": ["text", "image", "video"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt", "recommend": {"kv": ["int8", "nvfp4"], "context": 262144}},
    {"id": "Muse-Glimmer-1.5-30B", "name": "Muse Glimmer 1.5", "type": "dense", "maxContext": 1048576, "input": ["text", "image", "video"], "expertsInRam": False, "pack": "https://huggingface.co/jesdga/Muse-Glimmer-1.5-Basalt", "recommend": {"kv": ["int8", "fp8"], "context": 262144}},
    {"id": "Mistral-5-Nano", "name": "Mistral 5 Nano", "type": "moe", "maxContext": 1048576, "input": ["text", "image"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/Mistral-5-Nano-Basalt", "recommend": {"kv": ["fp8"], "context": 262144}},
    {"id": "DeepSeek-V4.1-Flash", "name": "DeepSeek V4.1 Flash", "type": "moe", "maxContext": 1048576, "input": ["text", "image"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/DeepSeek-V4.1-Flash-1017-Basalt", "recommend": {"kv": ["fp8"], "context": 262144}},
    {"id": "Qwen3.8-Flash-Next", "name": "Qwen3.8 Flash-Next", "type": "moe", "maxContext": 262144, "input": ["text", "image", "video"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/Qwen3.8-Flash-Next-Basalt", "recommend": {"kv": ["int8", "nvfp4"], "context": 262144}},
    {"id": "Qwen3.8-27B", "name": "Qwen3.8 27B", "type": "dense", "maxContext": 262144, "input": ["text", "image", "video"], "expertsInRam": False, "pack": "https://huggingface.co/jesdga/Qwen3.8-27B-Basalt", "recommend": {"kv": ["int8", "nvfp4"], "context": 262144}},
    {"id": "Gemma-4-26B-A4B", "name": "Gemma 4 26B A4B", "type": "moe", "maxContext": 262144, "input": ["text", "image"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/Gemma-4-Basalt", "recommend": {"kv": ["fp8"], "context": 262144}},
    {"id": "Gemma-4-31B", "name": "Gemma 4 31B", "type": "dense", "maxContext": 262144, "input": ["text", "image"], "expertsInRam": False, "pack": "https://huggingface.co/jesdga/Gemma-4-Basalt", "recommend": {"kv": ["fp8"], "context": 131072}},
    {"id": "Hy4-flash", "name": "Hy4-flash", "type": "moe", "maxContext": 1048576, "input": ["text", "image"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/Hy4-flash-Basalt", "recommend": {"kv": ["fp8", "fp16"], "context": 262144}},
    {"id": "Inkling-2-Mini", "name": "Inkling 2 Mini", "type": "moe", "maxContext": 1048576, "input": ["text", "image"], "expertsInRam": True, "pack": "https://huggingface.co/jesdga/Inkling-2-Mini-Basalt", "recommend": {"kv": ["fp8", "nvfp4"], "context": 262144}},
    {"id": "ERNIE-5.5-Flash", "name": "ERNIE 5.5 Flash", "type": "moe", "maxContext": 1048576, "input": ["text"], "expertsInRam": True, "pack": "https://huggingface.co/florian862-art/ERNIE-5.5-Flash-Preview-Basalt", "recommend": {"kv": ["fp8"], "context": 262144}},
]


def parse_repo_id(repo_or_url: str) -> str:
    s = (repo_or_url or "").strip()
    s = re.sub(r"^https?://(?:www\.)?huggingface\.co/", "", s, flags=re.IGNORECASE)
    s = s.split("/tree/")[0].split("/blob/")[0].split("?")[0].strip("/")
    parts = s.split("/")
    if len(parts) >= 2:
        return f"{parts[0]}/{parts[1]}"
    return s


class ModelHub:
    def __init__(self, settings_store: SettingsStore) -> None:
        self.settings_store = settings_store
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_flags: dict[str, threading.Event] = {}

    def _hf_headers(self) -> dict[str, str]:
        s = self.settings_store.get()
        token = (s.get("hf_token") or os.environ.get("HF_TOKEN") or "").strip()
        headers = {"User-Agent": "BasaltStudio/0.1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def primary_models_dir(self) -> Path:
        s = self.settings_store.get()
        dirs = s.get("models_dirs") or []
        if dirs:
            p = Path(dirs[0])
        else:
            p = Path(s.get("basalt_root") or (Path.home() / "app" / "basalt")) / "models"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def get_catalog(self) -> list[dict[str, Any]]:
        """Read official model catalog from basalt_root/docs/models/models.json."""
        s = self.settings_store.get()
        basalt_root = Path(s.get("basalt_root") or (Path.home() / "app" / "basalt"))
        models_json = basalt_root / "docs" / "models" / "models.json"
        raw_list: list[dict[str, Any]] = []
        if models_json.is_file():
            try:
                parsed = json.loads(models_json.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("models"), list):
                    raw_list = parsed["models"]
            except Exception:
                pass
        if not raw_list:
            raw_list = list(FALLBACK_CATALOG)

        catalog: list[dict[str, Any]] = []
        for entry in raw_list:
            pack_url = entry.get("pack")
            if not pack_url:
                continue  # skip models without published HF packs (e.g. convert-only)
            repo_id = parse_repo_id(pack_url)
            catalog.append({
                "id": entry.get("id", repo_id),
                "name": entry.get("name", entry.get("id", repo_id)),
                "type": entry.get("type", "moe"),
                "maxContext": entry.get("maxContext", 262144),
                "input": entry.get("input", ["text"]),
                "expertsInRam": bool(entry.get("expertsInRam", False)),
                "pack_url": pack_url,
                "repo_id": repo_id,
                "successor": entry.get("successor"),
                "recommend": entry.get("recommend") or {},
            })
        return catalog

    async def list_repo_packs(self, repo_or_url: str, local_filenames: set[str] | None = None) -> dict[str, Any]:
        """Query Hugging Face API for all .basalt packs in a repository, grouping multi-part files."""
        repo_id = parse_repo_id(repo_or_url)
        if "/" not in repo_id:
            raise ValueError(f"Invalid Hugging Face repository: {repo_or_url!r} (expected owner/repo)")

        api_url = f"https://huggingface.co/api/models/{repo_id}/tree/main"
        params = {"recursive": "true"}

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            r = await client.get(api_url, params=params, headers=self._hf_headers())
            if r.status_code == 401 or r.status_code == 403:
                raise PermissionError(
                    f"Repository '{repo_id}' requires authentication or license acceptance on Hugging Face. "
                    "Add your HF Token in Settings."
                )
            if r.status_code == 404:
                raise FileNotFoundError(f"Hugging Face repository not found: {repo_id}")
            r.raise_for_status()
            items = r.json()

        local_lower = {f.lower() for f in (local_filenames or set())}
        singles: list[dict[str, Any]] = []
        grouped: dict[str, dict[str, Any]] = {}

        for item in items:
            if item.get("type") != "file":
                continue
            rel_path = item.get("path") or ""
            if not rel_path.lower().endswith(".basalt"):
                continue
            fname = Path(rel_path).name
            size = int(item.get("size") or (item.get("lfs") or {}).get("size") or 0)

            m = _PART_RE.match(fname)
            if m:
                base_key = str(Path(rel_path).parent / m.group("base"))
                grp = grouped.setdefault(
                    base_key,
                    {
                        "name": m.group("base"),
                        "primary_filename": "",
                        "files": [],
                        "total_size": 0,
                        "part_count": int(m.group("total")),
                        "is_multipart": True,
                    },
                )
                grp["files"].append({"path": rel_path, "filename": fname, "size": size, "part": int(m.group("part"))})
                grp["total_size"] += size
            else:
                singles.append({
                    "name": Path(fname).stem,
                    "primary_filename": fname,
                    "files": [{"path": rel_path, "filename": fname, "size": size, "part": 1}],
                    "total_size": size,
                    "size_gib": round(size / (1024 ** 3), 2),
                    "part_count": 1,
                    "is_multipart": False,
                    "installed": fname.lower() in local_lower,
                })

        packs: list[dict[str, Any]] = list(singles)
        for grp in grouped.values():
            grp["files"].sort(key=lambda f: f["part"])
            first_fname = grp["files"][0]["filename"]
            grp["primary_filename"] = first_fname
            grp["size_gib"] = round(grp["total_size"] / (1024 ** 3), 2)
            grp["installed"] = all(f["filename"].lower() in local_lower for f in grp["files"])
            packs.append(grp)

        packs.sort(key=lambda p: (p["size_gib"], p["name"].lower()))
        return {
            "repo_id": repo_id,
            "repo_url": f"https://huggingface.co/{repo_id}",
            "packs": packs,
        }

    # ---------- Resumable Background Download Manager ----------
    def list_downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda j: j["created_at"], reverse=True)
        return [dict(j) for j in jobs]

    def start_download(
        self,
        *,
        repo_id: str,
        pack_name: str,
        files: list[dict[str, Any]],
        dest_dir: str | None = None,
    ) -> dict[str, Any]:
        repo_id = parse_repo_id(repo_id)
        if not files:
            raise ValueError("No files specified for download")

        target_dir = Path(dest_dir) if dest_dir else self.primary_models_dir()
        target_dir.mkdir(parents=True, exist_ok=True)

        # Prevent duplicate active downloads of the same pack
        with self._lock:
            for existing in self._jobs.values():
                if (
                    existing["repo_id"] == repo_id
                    and existing["pack_name"] == pack_name
                    and existing["status"] in ("queued", "downloading")
                ):
                    return dict(existing)

        total_bytes = sum(int(f.get("size") or 0) for f in files)
        job_id = f"dl_{uuid.uuid4().hex[:10]}"
        cancel_ev = threading.Event()
        job = {
            "id": job_id,
            "repo_id": repo_id,
            "pack_name": pack_name,
            "dest_dir": str(target_dir),
            "files": files,
            "status": "queued",  # queued | downloading | completed | cancelled | error
            "downloaded_bytes": 0,
            "total_bytes": total_bytes,
            "percent": 0.0,
            "speed_mb_s": 0.0,
            "eta_s": None,
            "current_file": files[0]["filename"],
            "current_part": 1,
            "total_parts": len(files),
            "final_model_path": str((target_dir / files[0]["filename"]).resolve()),
            "error": "",
            "created_at": time.time(),
            "updated_at": time.time(),
        }

        with self._lock:
            self._jobs[job_id] = job
            self._cancel_flags[job_id] = cancel_ev

        t = threading.Thread(target=self._run_download, args=(job_id,), daemon=True)
        t.start()
        return dict(job)

    def cancel_download(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            ev = self._cancel_flags.get(job_id)
            job = self._jobs.get(job_id)
            if ev:
                ev.set()
            if job and job["status"] in ("queued", "downloading"):
                job["status"] = "cancelled"
                job["updated_at"] = time.time()
            return dict(job) if job else {"id": job_id, "status": "not_found"}

    def _update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.update(fields)
            job["updated_at"] = time.time()

    def _run_download(self, job_id: str) -> None:
        with self._lock:
            job = dict(self._jobs[job_id])
            cancel_ev = self._cancel_flags[job_id]

        repo_id = job["repo_id"]
        dest_dir = Path(job["dest_dir"])
        files = job["files"]
        headers = self._hf_headers()

        self._update_job(job_id, status="downloading", error="")

        completed_files_bytes = 0
        speed_window_t = time.monotonic()
        speed_window_bytes = 0
        smoothed_speed = 0.0

        try:
            with httpx.Client(
                timeout=httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0),
                follow_redirects=True,
            ) as client:
                for idx, f in enumerate(files, start=1):
                    if cancel_ev.is_set():
                        self._update_job(job_id, status="cancelled")
                        return

                    rel_path = f["path"]
                    fname = f["filename"]
                    expected_size = int(f.get("size") or 0)
                    final_path = dest_dir / fname
                    part_path = dest_dir / (fname + ".part")

                    # Skip already-complete part
                    if final_path.is_file() and (expected_size == 0 or final_path.stat().st_size == expected_size):
                        completed_files_bytes += final_path.stat().st_size
                        pct = (completed_files_bytes / job["total_bytes"] * 100.0) if job["total_bytes"] > 0 else 100.0
                        self._update_job(
                            job_id,
                            current_file=fname,
                            current_part=idx,
                            downloaded_bytes=completed_files_bytes,
                            percent=round(min(pct, 100.0), 1),
                        )
                        continue

                    existing = part_path.stat().st_size if part_path.is_file() else 0
                    req_headers = dict(headers)
                    if existing > 0:
                        req_headers["Range"] = f"bytes={existing}-"

                    url = f"https://huggingface.co/{repo_id}/resolve/main/{rel_path}"
                    self._update_job(job_id, current_file=fname, current_part=idx)

                    with client.stream("GET", url, headers=req_headers) as resp:
                        if resp.status_code == 416 and existing > 0:
                            # Already complete on disk in .part
                            part_path.replace(final_path)
                            completed_files_bytes += final_path.stat().st_size
                            continue

                        if resp.status_code in (401, 403):
                            raise PermissionError(
                                f"Access denied downloading {fname} from {repo_id}. "
                                "Set your Hugging Face token in Settings."
                            )
                        resp.raise_for_status()

                        # If server ignored Range (200 instead of 206), restart file from 0
                        if resp.status_code == 200:
                            existing = 0
                            mode = "wb"
                            cl = int(resp.headers.get("content-length") or 0)
                            if cl > 0 and expected_size == 0:
                                expected_size = cl
                                with self._lock:
                                    self._jobs[job_id]["total_bytes"] += cl
                        else:
                            mode = "ab"

                        file_bytes = existing
                        with open(part_path, mode) as out_f:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                                if cancel_ev.is_set():
                                    self._update_job(job_id, status="cancelled", speed_mb_s=0.0, eta_s=None)
                                    return
                                if not chunk:
                                    continue
                                out_f.write(chunk)
                                n = len(chunk)
                                file_bytes += n
                                speed_window_bytes += n

                                now = time.monotonic()
                                dt = now - speed_window_t
                                if dt >= 0.4:
                                    inst_speed = (speed_window_bytes / (1024 * 1024)) / dt
                                    smoothed_speed = inst_speed if smoothed_speed == 0 else (0.7 * smoothed_speed + 0.3 * inst_speed)
                                    speed_window_t = now
                                    speed_window_bytes = 0

                                    total_dl = completed_files_bytes + file_bytes
                                    with self._lock:
                                        tot = self._jobs[job_id]["total_bytes"]
                                    pct = (total_dl / tot * 100.0) if tot > 0 else 0.0
                                    rem_mb = max(tot - total_dl, 0) / (1024 * 1024)
                                    eta = int(rem_mb / smoothed_speed) if smoothed_speed > 0.05 else None
                                    self._update_job(
                                        job_id,
                                        downloaded_bytes=total_dl,
                                        percent=round(min(pct, 99.9), 1),
                                        speed_mb_s=round(smoothed_speed, 1),
                                        eta_s=eta,
                                    )

                    if expected_size > 0 and part_path.stat().st_size != expected_size:
                        raise IOError(
                            f"Incomplete download for {fname}: got {part_path.stat().st_size} bytes, expected {expected_size}"
                        )
                    part_path.replace(final_path)
                    completed_files_bytes += final_path.stat().st_size

            self._update_job(
                job_id,
                status="completed",
                downloaded_bytes=completed_files_bytes,
                total_bytes=max(completed_files_bytes, job["total_bytes"]),
                percent=100.0,
                speed_mb_s=0.0,
                eta_s=0,
            )
        except Exception as exc:
            if not cancel_ev.is_set():
                self._update_job(job_id, status="error", error=str(exc), speed_mb_s=0.0, eta_s=None)

    def delete_local_model(self, model_path: str) -> dict[str, Any]:
        """Delete a local .basalt model file (and all sibling parts if multi-part)."""
        p = Path(model_path).resolve()
        if not p.is_file() or p.suffix.lower() != ".basalt":
            raise FileNotFoundError(f"Model file not found: {model_path}")

        deleted: list[str] = []
        m = _PART_RE.match(p.name)
        if m:
            base = m.group("base")
            for sibling in p.parent.glob(f"{base}-*-of-*.basalt"):
                sibling.unlink()
                deleted.append(str(sibling))
        else:
            p.unlink()
            deleted.append(str(p))
        return {"ok": True, "deleted": deleted}
