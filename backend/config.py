"""Configuration and settings management for Basalt Studio."""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

# When frozen with PyInstaller, bundled read-only assets live in sys._MEIPASS,
# while writable user data (data/, engine/, models/) lives beside the executable.
if getattr(sys, "frozen", False):
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_ROOT = Path(sys.executable).resolve().parent
else:
    BUNDLE_ROOT = Path(__file__).resolve().parent.parent
    APP_ROOT = BUNDLE_ROOT

DATA_DIR = APP_ROOT / "data"
CONVERSATIONS_JSON_DIR = DATA_DIR / "conversations"
PREVIEWS_DIR = DATA_DIR / "previews"
DB_PATH = DATA_DIR / "conversations.db"
SETTINGS_PATH = DATA_DIR / "settings.json"
FRONTEND_DIR = BUNDLE_ROOT / "frontend"
ASSETS_DIR = BUNDLE_ROOT / "assets"

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful, skilled AI assistant running locally via Basalt. "
    "When the user asks you to build a web page, interactive app, UI component, game, chart, "
    "diagram, or visual demo, output a complete, self-contained fenced code block "
    "(e.g. ```html ... ``` with inline CSS and JS, ```svg ... ```, or ```mermaid ... ```) "
    "so it renders immediately in the built-in preview window."
)

_HOME = Path.home()
_DEFAULT_BASALT_ROOT = _HOME / "app" / "basalt"

DEFAULT_SETTINGS: dict[str, Any] = {
    "basalt_bin": str(_DEFAULT_BASALT_ROOT / "bin" / "basalt.exe"),
    "basalt_root": str(_DEFAULT_BASALT_ROOT),
    "models_dirs": [str(_DEFAULT_BASALT_ROOT / "models")],
    "selected_model_path": "",
    "host": "127.0.0.1",
    "port": 9191,
    "kv": "auto",
    "max_context": 266425,
    "vision": "dynamic",
    "api_key_file": str(_HOME / "AppData" / "Local" / "Basalt" / "api-key.txt"),
    "api_key_override": "",
    "hf_token": "",
    "extra_args": "",
    "stop_basalt_on_exit": True,
    "auto_open_preview": True,
    "default_system_prompt": DEFAULT_SYSTEM_PROMPT,
    "temperature": 0.7,
    "top_p": 0.95,
    "max_tokens": 16384,
    "reasoning_effort": "auto",
}


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONVERSATIONS_JSON_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)


class SettingsStore:
    def __init__(self, path: Path = SETTINGS_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        ensure_data_dirs()
        if not self.path.exists():
            self._write(DEFAULT_SETTINGS)

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def get(self) -> dict[str, Any]:
        with self._lock:
            merged = dict(DEFAULT_SETTINGS)
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        merged.update(loaded)
                except Exception:
                    pass
            return merged

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = dict(DEFAULT_SETTINGS)
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        current.update(loaded)
                except Exception:
                    pass
            for k, v in patch.items():
                if k in DEFAULT_SETTINGS:
                    current[k] = v
            self._write(current)
            return current

    def read_api_key(self) -> str:
        s = self.get()
        if s.get("api_key_override"):
            return str(s["api_key_override"]).strip()
        key_file = s.get("api_key_file") or ""
        if key_file:
            p = Path(key_file)
            if p.is_file():
                try:
                    for line in p.read_text(encoding="utf-8").splitlines():
                        line = line.strip()
                        if line:
                            return line
                except Exception:
                    pass
        return ""
