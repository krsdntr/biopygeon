"""Local configuration management for Biopygeon (optional polite-pool email & S2 key)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict


def get_app_dir() -> Path:
    """Return a writable configuration directory with safe fallback."""
    candidates = [
        Path.home() / ".biopygeon",
        Path.cwd() / ".biopygeon",
    ]
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            test_file = path / ".write_test"
            test_file.write_text("ok", encoding="utf-8")
            test_file.unlink(missing_ok=True)
            return path
        except OSError:
            continue
    fallback = Path(os.environ.get("TEMP", ".")) / "biopygeon"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def get_config_path() -> Path:
    return get_app_dir() / "config.json"


def load_config() -> Dict[str, Any]:
    path = get_config_path()
    if not path.exists():
        return {"email": "", "s2_key": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "email": str(data.get("email", "") or "").strip(),
                "s2_key": str(data.get("s2_key", "") or "").strip(),
            }
    except Exception:
        pass
    return {"email": "", "s2_key": ""}


def save_config(email: str | None = None, s2_key: str | None = None) -> Dict[str, Any]:
    cfg = load_config()
    if email is not None:
        cfg["email"] = email.strip()
    if s2_key is not None:
        cfg["s2_key"] = s2_key.strip()
    path = get_config_path()
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def get_user_email() -> str:
    return load_config().get("email", "")


def get_s2_key() -> str:
    return load_config().get("s2_key", "")


def get_runs_dir() -> Path:
    runs_dir = Path.home() / "Biopygeon_Runs"
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)
        return runs_dir
    except OSError:
        alt = get_app_dir() / "runs"
        alt.mkdir(parents=True, exist_ok=True)
        return alt
