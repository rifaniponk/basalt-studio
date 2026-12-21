"""Basalt Engine version checker, one-click prebuilt installer/updater, and source rebuild manager."""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from backend.basalt_manager import BasaltManager
from backend.config import APP_ROOT, DATA_DIR, SettingsStore

GITHUB_RELEASES_API = "https://api.github.com/repos/jesdga95/basalt/releases/latest"
ENGINE_MANAGED_DIR = APP_ROOT / "engine" / "basalt"
ENGINE_DOWNLOADS_DIR = DATA_DIR / "engine_downloads"

_SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+._]?([0-9A-Za-z.-]+))?")


def parse_semver(ver: str | None) -> tuple[int, int, int] | None:
    if not ver:
        return None
    m = _SEMVER_RE.search(ver.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def detect_windows_arch() -> str:
    mach = (platform.machine() or "").lower()
    if mach in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def _find_vcvarsall() -> Path | None:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvarsall.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvarsall.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvarsall.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Auxiliary\Build\vcvarsall.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvarsall.bat"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    vswhere = Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")
    if vswhere.is_file():
        try:
            res = subprocess.run(
                [str(vswhere), "-latest", "-products", "*", "-property", "installationPath"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            inst = res.stdout.strip()
            if inst:
                p = Path(inst) / "VC" / "Auxiliary" / "Build" / "vcvarsall.bat"
                if p.is_file():
                    return p
        except Exception:
            pass
    return None


class EngineUpdater:
    def __init__(self, settings_store: SettingsStore, basalt_manager: BasaltManager) -> None:
        self.settings_store = settings_store
        self.basalt_manager = basalt_manager
        self._lock = threading.Lock()
        self._release_cache: dict[str, Any] | None = None
        self._release_cache_ts: float = 0.0
        self._job: dict[str, Any] | None = None
        self._cancel_ev = threading.Event()

    def _run_quiet(self, cmd: list[str], cwd: Path | None = None, timeout: int = 15) -> tuple[int, str]:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            res = subprocess.run(
                cmd,
                cwd=str(cwd) if cwd and cwd.is_dir() else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=creationflags,
            )
            out = ((res.stdout or "") + ("\n" + res.stderr if res.stderr else "")).strip()
            return res.returncode, out
        except Exception as exc:
            return 1, str(exc)

    def inspect_local(self) -> dict[str, Any]:
        s = self.settings_store.get()
        basalt_bin = Path(s.get("basalt_bin") or "")
        basalt_root = Path(s.get("basalt_root") or "")

        # Also check managed fallback if configured path doesn't exist
        if not basalt_bin.is_file():
            managed_bin = ENGINE_MANAGED_DIR / "bin" / "basalt.exe"
            if managed_bin.is_file():
                basalt_bin = managed_bin
                basalt_root = ENGINE_MANAGED_DIR

        installed = basalt_bin.is_file()
        installed_version = ""
        install_mode = "missing"
        git_commit = ""
        git_branch = ""

        if installed:
            rc, out = self._run_quiet([str(basalt_bin), "--version"], cwd=basalt_root if basalt_root.is_dir() else basalt_bin.parent)
            if rc == 0 and out:
                first_line = out.splitlines()[0].strip()
                m = _SEMVER_RE.search(first_line)
                installed_version = f"v{m.group(1)}.{m.group(2)}.{m.group(3)}" if m else first_line

            if (basalt_root / ".git").exists():
                install_mode = "source_git"
                rc_c, out_c = self._run_quiet(["git", "-C", str(basalt_root), "rev-parse", "--short", "HEAD"])
                if rc_c == 0:
                    git_commit = out_c.strip()
                rc_b, out_b = self._run_quiet(["git", "-C", str(basalt_root), "rev-parse", "--abbrev-ref", "HEAD"])
                if rc_b == 0:
                    git_branch = out_b.strip()
            else:
                install_mode = "prebuilt"

        return {
            "installed": installed,
            "installed_version": installed_version,
            "install_mode": install_mode,
            "basalt_bin": str(basalt_bin) if installed else str(s.get("basalt_bin") or ""),
            "basalt_root": str(basalt_root) if installed else str(s.get("basalt_root") or ""),
            "managed_install_dir": str(ENGINE_MANAGED_DIR),
            "git_commit": git_commit,
            "git_branch": git_branch,
            "arch": detect_windows_arch(),
            "can_build_source": bool(install_mode == "source_git" and _find_vcvarsall() is not None),
        }

    async def fetch_latest_release(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            if not force and self._release_cache and (now - self._release_cache_ts) < 600:
                return dict(self._release_cache)

        arch = detect_windows_arch()
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "BasaltStudio/0.1",
        }
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            r = await client.get(GITHUB_RELEASES_API, headers=headers)
            r.raise_for_status()
            data = r.json()

        tag = str(data.get("tag_name") or "").strip()
        assets = data.get("assets") or []
        target_suffix = f"windows-{arch}.zip"
        matched_asset = None
        for a in assets:
            name = str(a.get("name") or "").lower()
            if name.endswith(target_suffix):
                matched_asset = a
                break
        if matched_asset is None:
            for a in assets:
                name = str(a.get("name") or "").lower()
                if "windows" in name and name.endswith(".zip"):
                    matched_asset = a
                    break

        body = str(data.get("body") or "").strip()
        summary = body[:1800] + ("…" if len(body) > 1800 else "")

        info = {
            "latest_version": tag,
            "release_name": str(data.get("name") or tag),
            "release_url": str(data.get("html_url") or "https://github.com/jesdga95/basalt/releases"),
            "published_at": str(data.get("published_at") or ""),
            "release_notes": summary,
            "asset_name": str(matched_asset.get("name") or "") if matched_asset else "",
            "asset_url": str(matched_asset.get("browser_download_url") or "") if matched_asset else "",
            "asset_size_bytes": int(matched_asset.get("size") or 0) if matched_asset else 0,
            "asset_size_mb": round(int(matched_asset.get("size") or 0) / (1024 * 1024), 1) if matched_asset else 0.0,
        }
        with self._lock:
            self._release_cache = info
            self._release_cache_ts = now
        return dict(info)

    async def check(self, force: bool = False) -> dict[str, Any]:
        local = self.inspect_local()
        remote: dict[str, Any] = {}
        remote_error = ""
        try:
            remote = await self.fetch_latest_release(force=force)
        except Exception as exc:
            remote_error = str(exc)

        inst_sv = parse_semver(local.get("installed_version"))
        lat_sv = parse_semver(remote.get("latest_version"))
        update_available = bool(local["installed"] and inst_sv and lat_sv and lat_sv > inst_sv)

        return {
            **local,
            **remote,
            "update_available": update_available,
            "remote_error": remote_error,
            "job": self.get_job(),
        }

    # ---------- Install / Update Background Job ----------
    def get_job(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._job) if self._job else None

    def _log(self, msg: str) -> None:
        with self._lock:
            if not self._job:
                return
            self._job["logs"].append(msg)
            if len(self._job["logs"]) > 300:
                self._job["logs"] = self._job["logs"][-300:]
            self._job["updated_at"] = time.time()

    def _update_job(self, **fields: Any) -> None:
        with self._lock:
            if not self._job:
                return
            self._job.update(fields)
            self._job["updated_at"] = time.time()

    def cancel(self) -> dict[str, Any]:
        self._cancel_ev.set()
        self._update_job(status="cancelled", stage="Cancelled")
        return self.get_job() or {"status": "idle"}

    def start_install(self, mode: str = "prebuilt") -> dict[str, Any]:
        with self._lock:
            if self._job and self._job["status"] == "running":
                return dict(self._job)
            self._cancel_ev.clear()
            self._job = {
                "mode": mode,
                "status": "running",  # running | completed | error | cancelled
                "stage": "Preparing...",
                "percent": 0.0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "speed_mb_s": 0.0,
                "installed_version": "",
                "target_dir": "",
                "error": "",
                "logs": [],
                "started_at": time.time(),
                "updated_at": time.time(),
            }

        target_fn = self._run_source_update if mode == "source" else self._run_prebuilt_install
        threading.Thread(target=target_fn, daemon=True).start()
        return self.get_job()  # type: ignore[return-value]

    def _find_uv_exe(self) -> str | None:
        found = shutil.which("uv")
        if found:
            return found
        # Check winget / standard user locations
        home = Path.home()
        for pat in [
            home / ".local" / "bin" / "uv.exe",
            home / ".cargo" / "bin" / "uv.exe",
        ]:
            if pat.is_file():
                return str(pat)
        winget_dir = home / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
        if winget_dir.is_dir():
            for p in winget_dir.rglob("uv.exe"):
                return str(p)
        return None

    def _ensure_uv_exe(self) -> str | None:
        existing = self._find_uv_exe()
        if existing:
            return existing
        # Auto-fetch standalone uv.exe into data/tools/uv/ so frozen binary users need zero Python/uv preinstalled
        arch = detect_windows_arch()
        triple = "aarch64-pc-windows-msvc" if arch == "arm64" else "x86_64-pc-windows-msvc"
        uv_ver = "0.12.19"
        tools_dir = DATA_DIR / "tools" / f"uv-{uv_ver}"
        uv_exe = tools_dir / "uv.exe"
        if uv_exe.is_file():
            return str(uv_exe)
        url = f"https://github.com/astral-sh/uv/releases/download/{uv_ver}/uv-{triple}.zip"
        self._log(f"uv not found on PATH; downloading standalone uv {uv_ver}...")
        tools_dir.mkdir(parents=True, exist_ok=True)
        zip_p = tools_dir / f"uv-{triple}.zip"
        try:
            with httpx.Client(timeout=60.0, follow_redirects=True) as client:
                r = client.get(url, headers={"User-Agent": "BasaltStudio/0.0.1"})
                r.raise_for_status()
                zip_p.write_bytes(r.content)
            with zipfile.ZipFile(zip_p, "r") as zf:
                zf.extractall(tools_dir)
            zip_p.unlink(missing_ok=True)
            for candidate in tools_dir.rglob("uv.exe"):
                return str(candidate)
        except Exception as exc:
            self._log(f"Warning: could not auto-download uv: {exc}")
        return None

    def _setup_python_env(self, target_dir: Path) -> None:
        """Create/sync .venv inside the Basalt folder using uv (auto-downloaded if missing)."""
        self._update_job(stage="Setting up Basalt Python environment (.venv)...", percent=86.0)
        uv_exe = self._ensure_uv_exe()
        if uv_exe and (target_dir / "pyproject.toml").is_file():
            self._log(f"Running: {uv_exe} sync --locked --inexact")
            rc, out = self._run_quiet(
                [uv_exe, "sync", "--locked", "--inexact", "--project", str(target_dir)],
                cwd=target_dir,
                timeout=300,
            )
            if out:
                for ln in out.splitlines()[-15:]:
                    self._log(ln)
            if rc == 0:
                return
            self._log(f"uv sync exited with {rc}, falling back to pip...")

        if getattr(os.sys, "frozen", False):
            raise RuntimeError("Could not set up Basalt's Python environment via uv. Please check internet connection or install uv.")

        # Fallback: create .venv with current Python and install dependencies from pyproject.toml or requirements.txt
        venv_dir = target_dir / ".venv"
        venv_py = venv_dir / "Scripts" / "python.exe"
        if not venv_py.is_file():
            self._log("Creating .venv with Python...")
            rc, out = self._run_quiet([os.sys.executable, "-m", "venv", str(venv_dir)], cwd=target_dir, timeout=120)
            if rc != 0:
                raise RuntimeError(f"Failed to create .venv: {out}")

        deps: list[str] = []
        req_file = target_dir / "requirements.txt"
        pyproj = target_dir / "pyproject.toml"
        if req_file.is_file():
            rc, out = self._run_quiet([str(venv_py), "-m", "pip", "install", "-r", str(req_file)], cwd=target_dir, timeout=300)
            if rc != 0:
                raise RuntimeError(f"pip install failed: {out}")
            return
        if pyproj.is_file():
            try:
                import tomllib
                parsed = tomllib.loads(pyproj.read_text(encoding="utf-8"))
                deps = list((parsed.get("project") or {}).get("dependencies") or [])
            except Exception:
                deps = []
        if deps:
            self._log(f"Installing {len(deps)} Python packages into .venv...")
            rc, out = self._run_quiet([str(venv_py), "-m", "pip", "install", *deps], cwd=target_dir, timeout=300)
            if rc != 0:
                raise RuntimeError(f"pip install failed: {out}")

    def _run_prebuilt_install(self) -> None:
        try:
            # 1. Fetch latest release metadata synchronously
            self._update_job(stage="Fetching latest Basalt release from GitHub...", percent=3.0)
            self._log("Querying GitHub Releases for jesdga95/basalt...")
            arch = detect_windows_arch()
            with httpx.Client(timeout=20.0, follow_redirects=True) as client:
                r = client.get(
                    GITHUB_RELEASES_API,
                    headers={"Accept": "application/vnd.github+json", "User-Agent": "BasaltStudio/0.1"},
                )
                r.raise_for_status()
                rel = r.json()

            tag = str(rel.get("tag_name") or "").strip()
            assets = rel.get("assets") or []
            target_suffix = f"windows-{arch}.zip"
            asset = next((a for a in assets if str(a.get("name") or "").lower().endswith(target_suffix)), None)
            if asset is None:
                asset = next((a for a in assets if "windows" in str(a.get("name") or "").lower() and str(a.get("name") or "").lower().endswith(".zip")), None)
            if asset is None:
                raise RuntimeError(f"No Windows ({arch}) zip archive found in release {tag}")

            asset_name = str(asset["name"])
            asset_url = str(asset["browser_download_url"])
            total_bytes = int(asset.get("size") or 0)
            self._log(f"Found release {tag}: {asset_name} ({round(total_bytes / (1024 * 1024), 1)} MiB)")

            # 2. Stop managed Basalt server if running
            if self.basalt_manager.is_managed_running():
                self._update_job(stage="Stopping running Basalt server...", percent=5.0)
                self._log("Stopping managed Basalt server before updating files...")
                self.basalt_manager.stop()
                time.sleep(0.5)

            # 3. Download release archive with streaming progress
            ENGINE_DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
            zip_path = ENGINE_DOWNLOADS_DIR / asset_name
            part_path = ENGINE_DOWNLOADS_DIR / (asset_name + ".part")
            self._update_job(stage=f"Downloading {asset_name}...", total_bytes=total_bytes, percent=6.0)

            existing = part_path.stat().st_size if part_path.is_file() else 0
            if zip_path.is_file() and (total_bytes == 0 or zip_path.stat().st_size == total_bytes):
                self._log(f"Using cached archive: {zip_path.name}")
                self._update_job(downloaded_bytes=zip_path.stat().st_size, percent=68.0)
            else:
                req_headers = {"User-Agent": "BasaltStudio/0.1"}
                if existing > 0:
                    req_headers["Range"] = f"bytes={existing}-"

                with httpx.Client(timeout=httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0), follow_redirects=True) as client:
                    with client.stream("GET", asset_url, headers=req_headers) as resp:
                        if resp.status_code == 416 and existing > 0:
                            part_path.replace(zip_path)
                        else:
                            resp.raise_for_status()
                            if resp.status_code == 200:
                                existing = 0
                                mode = "wb"
                                cl = int(resp.headers.get("content-length") or 0)
                                if cl > 0 and total_bytes == 0:
                                    total_bytes = cl
                                    self._update_job(total_bytes=cl)
                            else:
                                mode = "ab"

                            dl_bytes = existing
                            win_t = time.monotonic()
                            win_b = 0
                            speed = 0.0
                            with open(part_path, mode) as out_f:
                                for chunk in resp.iter_bytes(chunk_size=512 * 1024):
                                    if self._cancel_ev.is_set():
                                        self._update_job(status="cancelled", stage="Cancelled")
                                        return
                                    if not chunk:
                                        continue
                                    out_f.write(chunk)
                                    n = len(chunk)
                                    dl_bytes += n
                                    win_b += n
                                    now = time.monotonic()
                                    if now - win_t >= 0.35:
                                        inst = (win_b / (1024 * 1024)) / (now - win_t)
                                        speed = inst if speed == 0 else (0.7 * speed + 0.3 * inst)
                                        win_t = now
                                        win_b = 0
                                        pct = 6.0 + (62.0 * dl_bytes / total_bytes) if total_bytes > 0 else 40.0
                                        self._update_job(
                                            downloaded_bytes=dl_bytes,
                                            percent=round(min(pct, 68.0), 1),
                                            speed_mb_s=round(speed, 1),
                                        )
                            part_path.replace(zip_path)

            if self._cancel_ev.is_set():
                return

            # 4. Decide install directory:
            #    - If current basalt_root is already a prebuilt folder (no .git), update in place (preserving models/ and .venv/).
            #    - Otherwise (not installed, or currently a git checkout), install cleanly into APP_ROOT/engine/basalt!
            s = self.settings_store.get()
            cur_root = Path(s.get("basalt_root") or "")
            if cur_root.is_dir() and (cur_root / "bin" / "basalt.exe").is_file() and not (cur_root / ".git").exists():
                target_dir = cur_root
            else:
                target_dir = ENGINE_MANAGED_DIR
            target_dir.mkdir(parents=True, exist_ok=True)
            self._update_job(stage=f"Extracting {asset_name}...", percent=72.0, speed_mb_s=0.0, target_dir=str(target_dir))
            self._log(f"Extracting archive into {target_dir}...")

            staging_dir = ENGINE_DOWNLOADS_DIR / f"_extract_{int(time.time())}"
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            staging_dir.mkdir(parents=True, exist_ok=True)
            try:
                with zipfile.ZipFile(zip_path, "r") as zf:
                    zf.extractall(staging_dir)

                # Unwrap top-level folder if archive contains one folder (e.g. basalt-v0.10.0-windows-x64/)
                entries = list(staging_dir.iterdir())
                src_root = entries[0] if (len(entries) == 1 and entries[0].is_dir()) else staging_dir

                # Copy/replace engine subdirectories and top-level files while preserving models/ and .venv/
                for item in src_root.iterdir():
                    if item.name.lower() in ("models", ".venv"):
                        continue
                    dest = target_dir / item.name
                    if item.is_dir():
                        if dest.exists():
                            shutil.rmtree(dest, ignore_errors=True)
                        shutil.copytree(item, dest, dirs_exist_ok=True)
                    else:
                        shutil.copy2(item, dest)
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)

            basalt_exe = target_dir / "bin" / "basalt.exe"
            if not basalt_exe.is_file():
                raise RuntimeError(f"Extraction succeeded but basalt.exe was not found at {basalt_exe}")
            self._log("Extraction complete.")

            # 5. Setup Python .venv for Basalt's server
            self._setup_python_env(target_dir)

            # 6. Update Basalt Studio settings to point to the newly installed/updated Basalt binary
            #    while preserving existing model directories (and adding a default models/ dir if none exists).
            existing_dirs = [d for d in (s.get("models_dirs") or []) if d and Path(d).is_dir()]
            if not existing_dirs:
                default_models = APP_ROOT / "models"
                default_models.mkdir(parents=True, exist_ok=True)
                existing_dirs = [str(default_models)]

            self.settings_store.update({
                "basalt_bin": str(basalt_exe),
                "basalt_root": str(target_dir),
                "models_dirs": existing_dirs,
            })

            # 7. Verify installation (--version + doctor)
            self._update_job(stage="Verifying installation with basalt doctor...", percent=95.0)
            rc_v, out_v = self._run_quiet([str(basalt_exe), "--version"], cwd=target_dir)
            ver_str = out_v.splitlines()[0].strip() if (rc_v == 0 and out_v) else tag
            self._log(f"Installed Basalt version: {ver_str}")

            rc_d, out_d = self._run_quiet([str(basalt_exe), "doctor"], cwd=target_dir, timeout=30)
            if out_d:
                for ln in out_d.splitlines():
                    self._log(ln)

            # Clear release cache so next check reflects updated state immediately
            with self._lock:
                self._release_cache_ts = 0.0

            self._update_job(
                status="completed",
                stage=f"Basalt {ver_str} installed and ready!",
                percent=100.0,
                installed_version=ver_str,
            )
        except Exception as exc:
            if not self._cancel_ev.is_set():
                self._log(f"ERROR: {exc}")
                self._update_job(status="error", stage="Install failed", error=str(exc), speed_mb_s=0.0)

    def _run_source_update(self) -> None:
        try:
            s = self.settings_store.get()
            basalt_root = Path(s.get("basalt_root") or "")
            if not (basalt_root / ".git").exists():
                raise RuntimeError(f"{basalt_root} is not a git repository. Use Prebuilt Release update instead.")

            vcvars = _find_vcvarsall()
            if vcvars is None:
                raise RuntimeError("Visual Studio 2022 Build Tools (vcvarsall.bat) not found. Use Prebuilt Release update instead.")

            if self.basalt_manager.is_managed_running():
                self._update_job(stage="Stopping running Basalt server...", percent=5.0)
                self.basalt_manager.stop()
                time.sleep(0.5)

            self._update_job(stage="Pulling latest source from GitHub (git pull)...", percent=10.0, target_dir=str(basalt_root))
            self._log("Running: git pull --ff-only")
            rc, out = self._run_quiet(["git", "-C", str(basalt_root), "pull", "--ff-only"], cwd=basalt_root, timeout=120)
            if out:
                for ln in out.splitlines()[-20:]:
                    self._log(ln)
            if rc != 0:
                raise RuntimeError(f"git pull failed (exit {rc})")

            build_dir = basalt_root / "build"
            self._update_job(stage="Configuring CMake (all models)...", percent=22.0)
            cfg_cmd = (
                f'"{vcvars}" x64 && cmake -S "{basalt_root}" -B "{build_dir}" -G Ninja '
                '-DCMAKE_BUILD_TYPE=Release -DBASALT_MODELS=all -DBASALT_PYTHON_ENV=OFF '
                '-DCMAKE_POLICY_DEFAULT_CMP0141=NEW -DCMAKE_MSVC_DEBUG_INFORMATION_FORMAT=Embedded'
            )
            self._log("Configuring CMake Ninja build...")
            rc, out = self._run_quiet(["cmd", "/c", cfg_cmd], cwd=basalt_root, timeout=180)
            if out:
                for ln in out.splitlines()[-20:]:
                    self._log(ln)
            if rc != 0:
                raise RuntimeError(f"CMake configure failed (exit {rc})")

            self._update_job(stage="Building Basalt binaries from source (this may take a few minutes)...", percent=35.0)
            self._log("Building with Ninja...")
            build_cmd = f'"{vcvars}" x64 && cmake --build "{build_dir}"'
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.Popen(
                ["cmd", "/c", build_cmd],
                cwd=str(basalt_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            prog_re = re.compile(r"^\[(\d+)/(\d+)\]\s*(.*)")
            assert proc.stdout is not None
            for line in iter(proc.stdout.readline, ""):
                if self._cancel_ev.is_set():
                    proc.terminate()
                    self._update_job(status="cancelled", stage="Cancelled")
                    return
                ln = line.rstrip("\r\n")
                m = prog_re.match(ln)
                if m:
                    done_n, tot_n = int(m.group(1)), max(int(m.group(2)), 1)
                    pct = 35.0 + (50.0 * done_n / tot_n)
                    self._update_job(percent=round(min(pct, 85.0), 1), stage=f"Compiling [{done_n}/{tot_n}]...")
                    if done_n == tot_n or done_n % 25 == 0 or "Linking" in m.group(3):
                        self._log(ln)
            proc.wait()
            if proc.returncode != 0:
                raise RuntimeError(f"Build failed with exit code {proc.returncode}")

            self._setup_python_env(basalt_root)

            basalt_exe = basalt_root / "bin" / "basalt.exe"
            self._update_job(stage="Verifying built binary...", percent=95.0)
            rc_v, out_v = self._run_quiet([str(basalt_exe), "--version"], cwd=basalt_root)
            ver_str = out_v.splitlines()[0].strip() if (rc_v == 0 and out_v) else "built"
            self._log(f"Built Basalt version: {ver_str}")
            rc_d, out_d = self._run_quiet([str(basalt_exe), "doctor"], cwd=basalt_root, timeout=30)
            if out_d:
                for ln in out_d.splitlines():
                    self._log(ln)

            self._update_job(
                status="completed",
                stage=f"Basalt {ver_str} rebuilt and ready!",
                percent=100.0,
                installed_version=ver_str,
            )
        except Exception as exc:
            if not self._cancel_ev.is_set():
                self._log(f"ERROR: {exc}")
                self._update_job(status="error", stage="Build failed", error=str(exc))
