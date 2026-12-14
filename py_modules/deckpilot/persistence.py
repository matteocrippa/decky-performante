from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

from .constants import DEFAULT_FLOOR_TDP_W, DEFAULT_TARGET_FPS, SETTINGS_FILENAME


SETTINGS_SCHEMA_VERSION = 2

DEFAULT_SETTINGS: dict[str, Any] = {
    "schema_version": SETTINGS_SCHEMA_VERSION,
    "enabled": False,
    "manual_enabled": False,
    "manual_tdp_w": 12.0,
    "target_fps": DEFAULT_TARGET_FPS,
    "floor_tdp_w": DEFAULT_FLOOR_TDP_W,
    "ac_ceiling_tdp_w": 15.0,
    "battery_ceiling_tdp_w": 15.0,
    "ac_default_manual_tdp_w": 15.0,
    "battery_default_manual_tdp_w": 10.0,
    "aggressiveness": "balanced",
    "restore_on_game_exit": True,
    "telemetry_enabled": False,
    "telemetry_path": "",
    "telemetry_format": "auto",
    "telemetry_stale_seconds": 5.0,
    "render_preset": "auto",
    "pause_below_battery_percent": 10,
    "profiles": {},  # key -> profile
}

MAX_PROFILES = 100


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def profile_key(app_id: Optional[str], power_source: str, display_mode: str, target_fps: int) -> str:
    app = app_id or "unknown"
    return f"{app}|{power_source}|{display_mode}|{target_fps}"


def _coerce_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _migrate_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Fill defaults for new keys, coerce numeric fields, and enforce floor <= ceilings."""
    migrated = _deep_merge(DEFAULT_SETTINGS, raw)

    for key in ("manual_tdp_w", "floor_tdp_w", "ac_ceiling_tdp_w", "battery_ceiling_tdp_w",
                "ac_default_manual_tdp_w", "battery_default_manual_tdp_w",
                "telemetry_stale_seconds", "pause_below_battery_percent"):
        migrated[key] = _coerce_float(migrated.get(key), float(DEFAULT_SETTINGS[key]))

    try:
        migrated["target_fps"] = int(migrated.get("target_fps", DEFAULT_TARGET_FPS))
    except (TypeError, ValueError):
        migrated["target_fps"] = DEFAULT_TARGET_FPS

    floor = migrated["floor_tdp_w"]
    migrated["ac_ceiling_tdp_w"] = max(floor, migrated["ac_ceiling_tdp_w"])
    migrated["battery_ceiling_tdp_w"] = max(floor, migrated["battery_ceiling_tdp_w"])

    if not isinstance(migrated.get("profiles"), dict):
        migrated["profiles"] = {}

    migrated["schema_version"] = SETTINGS_SCHEMA_VERSION
    return migrated


class SettingsStore:
    def __init__(self, settings_dir: str):
        self.settings_dir = Path(settings_dir)
        self.path = self.settings_dir / SETTINGS_FILENAME
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            try:
                self.settings_dir.mkdir(parents=True, exist_ok=True)
                if self.path.exists():
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        self._data = _migrate_settings(raw)
                    else:
                        self._data = copy.deepcopy(DEFAULT_SETTINGS)
                else:
                    self._data = copy.deepcopy(DEFAULT_SETTINGS)
                    self.save()
            except Exception:
                self._data = copy.deepcopy(DEFAULT_SETTINGS)
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self.settings_dir.mkdir(parents=True, exist_ok=True)
            tmp_fd, tmp_name = tempfile.mkstemp(prefix=".settings_", suffix=".json", dir=str(self.settings_dir))
            try:
                with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                    json.dump(self._data, f, separators=(",", ":"), sort_keys=True)
                os.replace(tmp_name, self.path)
            finally:
                try:
                    if os.path.exists(tmp_name):
                        os.remove(tmp_name)
                except Exception:
                    pass

    def get(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get_value(self, key: str, default: Any = None) -> Any:
        with self._lock:
            value = self._data.get(key, default)
            if isinstance(value, (dict, list)):
                return copy.deepcopy(value)
            return value

    def get_tuning_config(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(self._data.get("enabled", False)),
                "manual_enabled": bool(self._data.get("manual_enabled", False)),
                "manual_tdp_w": float(self._data.get("manual_tdp_w", 12.0)),
                "target_fps": self._data.get("target_fps", DEFAULT_TARGET_FPS),
                "floor_tdp_w": self._data.get("floor_tdp_w", DEFAULT_FLOOR_TDP_W),
                "ac_ceiling_tdp_w": self._data.get("ac_ceiling_tdp_w", 15.0),
                "battery_ceiling_tdp_w": self._data.get("battery_ceiling_tdp_w", 15.0),
                "ac_default_manual_tdp_w": float(self._data.get("ac_default_manual_tdp_w", 15.0)),
                "battery_default_manual_tdp_w": float(self._data.get("battery_default_manual_tdp_w", 10.0)),
                "aggressiveness": str(self._data.get("aggressiveness", "balanced")),
                "restore_on_game_exit": bool(self._data.get("restore_on_game_exit", True)),
                "telemetry_enabled": bool(self._data.get("telemetry_enabled", False)),
                "telemetry_path": str(self._data.get("telemetry_path", "") or ""),
                "telemetry_format": str(self._data.get("telemetry_format", "auto") or "auto"),
                "telemetry_stale_seconds": float(self._data.get("telemetry_stale_seconds", 5.0)),
                "render_preset": str(self._data.get("render_preset", "auto") or "auto"),
                "pause_below_battery_percent": float(self._data.get("pause_below_battery_percent", 10)),
            }

    def update(self, patch: dict[str, Any], save: bool = True) -> dict[str, Any]:
        with self._lock:
            before = self._data
            merged = _deep_merge(self._data, patch)
            if merged == before:
                return copy.deepcopy(self._data)
            self._data = merged
            if save:
                self.save()
            return copy.deepcopy(self._data)

    def set_profile(self, key: str, profile: dict[str, Any], save: bool = True) -> dict[str, Any]:
        with self._lock:
            profiles = self._data.setdefault("profiles", {})
            if not isinstance(profiles, dict):
                profiles = {}
                self._data["profiles"] = profiles
            new_profile = copy.deepcopy(profile)
            existing = profiles.get(key)
            # Skip rewrite when profile content is materially unchanged (ignore updated_at-only churn).
            if isinstance(existing, dict):
                existing_material = {k: v for k, v in existing.items() if k != "updated_at"}
                new_material = {k: v for k, v in new_profile.items() if k != "updated_at"}
                if existing_material == new_material and len(profiles) <= MAX_PROFILES:
                    return copy.deepcopy(existing)

            profiles[key] = new_profile

            # Bound on-disk/in-memory footprint by evicting oldest profiles.
            if len(profiles) > MAX_PROFILES:
                overflow = len(profiles) - MAX_PROFILES
                candidates = sorted(
                    ((k, (v.get("updated_at", 0) if isinstance(v, dict) else 0)) for k, v in profiles.items() if k != key),
                    key=lambda kv: kv[1],
                )
                for old_key, _ in candidates[:overflow]:
                    profiles.pop(old_key, None)
                # If only the current key remains (unlikely), allow temporary overage rather than evicting it.

            if save:
                self.save()
            return copy.deepcopy(profiles[key])

    def get_profile(self, key: str) -> Optional[dict[str, Any]]:
        with self._lock:
            profiles = self._data.get("profiles") or {}
            if not isinstance(profiles, dict):
                return None
            prof = profiles.get(key)
            if isinstance(prof, dict):
                return copy.deepcopy(prof)
            return None

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            profiles = self._data.get("profiles") or {}
            if not isinstance(profiles, dict):
                return []
            result = []
            for key, profile in profiles.items():
                if not isinstance(profile, dict):
                    continue
                item = copy.deepcopy(profile)
                item["key"] = key
                result.append(item)
            result.sort(key=lambda p: p.get("updated_at", 0), reverse=True)
            return result

    def delete_profile(self, key: str) -> bool:
        return self.reset_profile(key)

    def rename_profile(self, key: str, name: str) -> Optional[dict[str, Any]]:
        with self._lock:
            profiles = self._data.get("profiles") or {}
            if not isinstance(profiles, dict) or key not in profiles:
                return None
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return None
            profile["app_name"] = str(name)
            profiles[key] = profile
            self.save()
            return copy.deepcopy(profile)

    def merge_profile(self, key: str, patch: dict[str, Any]) -> Optional[dict[str, Any]]:
        with self._lock:
            profiles = self._data.get("profiles") or {}
            if not isinstance(profiles, dict) or key not in profiles:
                return None
            profile = profiles.get(key)
            if not isinstance(profile, dict):
                return None
            profile.update(copy.deepcopy(patch))
            profiles[key] = profile
            self.save()
            return copy.deepcopy(profile)

    def reset_profile(self, key: str) -> bool:
        with self._lock:
            profiles = self._data.get("profiles") or {}
            if isinstance(profiles, dict) and key in profiles:
                del profiles[key]
                self.save()
                return True
            return False
