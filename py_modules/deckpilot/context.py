from __future__ import annotations

import glob
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .constants import POWER_SUPPLY_ROOT

_DISCOVERY_TTL_SECONDS = 15.0
_power_supplies_cache: Optional[tuple[float, list[tuple[Path, str]]]] = None
_drm_paths_cache: Optional[tuple[float, list[Path]]] = None


@dataclass
class PowerContext:
    source: str  # "ac", "battery", "unknown"
    online: Optional[bool]
    battery_percent: Optional[float]
    status: Optional[str]


@dataclass
class AppContext:
    app_id: Optional[str]
    app_name: Optional[str]
    running: bool


@dataclass
class DisplayContext:
    mode: str  # "handheld", "external", "unknown"
    note: Optional[str] = None


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return None


def _discover_power_supplies() -> list[tuple[Path, str]]:
    global _power_supplies_cache
    now = time.monotonic()
    if _power_supplies_cache and (now - _power_supplies_cache[0]) < _DISCOVERY_TTL_SECONDS:
        return _power_supplies_cache[1]
    root = Path(POWER_SUPPLY_ROOT)
    supplies: list[tuple[Path, str]] = []
    if root.exists():
        try:
            for supply_path in sorted(root.iterdir()):
                supply_type = (_read_text(supply_path / "type") or "").lower()
                if not supply_type:
                    continue
                if "mains" in supply_type or "usb" in supply_type:
                    supplies.append((supply_path, "ac"))
                elif "battery" in supply_type:
                    supplies.append((supply_path, "battery"))
        except Exception:
            supplies = []
    _power_supplies_cache = (now, supplies)
    return supplies


def _discover_drm_status_paths() -> list[Path]:
    global _drm_paths_cache
    now = time.monotonic()
    if _drm_paths_cache and (now - _drm_paths_cache[0]) < _DISCOVERY_TTL_SECONDS:
        return _drm_paths_cache[1]
    try:
        paths = [Path(p) for p in sorted(glob.glob("/sys/class/drm/card*-*/status"))]
    except Exception:
        paths = []
    _drm_paths_cache = (now, paths)
    return paths


def detect_power_context() -> PowerContext:
    supplies = _discover_power_supplies()
    if not supplies:
        return PowerContext(source="unknown", online=None, battery_percent=None, status=None)

    ac_online: Optional[bool] = None
    battery_percent: Optional[float] = None
    battery_status: Optional[str] = None

    for supply_path, kind in supplies:
        if kind == "ac":
            online_txt = _read_text(supply_path / "online")
            if online_txt is not None and online_txt.isdigit():
                ac_online = (ac_online or False) or (online_txt == "1")
        elif kind == "battery":
            cap_txt = _read_text(supply_path / "capacity")
            if cap_txt and cap_txt.replace(".", "", 1).isdigit():
                try:
                    battery_percent = float(cap_txt)
                except Exception:
                    pass
            status_txt = _read_text(supply_path / "status")
            if status_txt:
                battery_status = status_txt

    if ac_online is True:
        source = "ac"
    elif ac_online is False:
        source = "battery"
    else:
        # Infer from battery status if AC node missing/ambiguous.
        st = (battery_status or "").lower()
        if st in {"charging", "full"}:
            source = "ac"
        elif st in {"discharging"}:
            source = "battery"
        else:
            source = "unknown"

    return PowerContext(
        source=source,
        online=ac_online,
        battery_percent=battery_percent,
        status=battery_status,
    )


def detect_display_context() -> DisplayContext:
    # Best-effort, non-authoritative: presence of connected non-internal DRM connectors can hint docked/external.
    try:
        status_paths = _discover_drm_status_paths()
        for status_path in status_paths:
            name = os.path.basename(status_path.parent.name)
            state = (_read_text(status_path) or "").lower()
            if state != "connected":
                continue
            if "edp" in name.lower() or "dsi" in name.lower() or "lvds" in name.lower():
                continue
            return DisplayContext(mode="external", note=name)
        if status_paths:
            return DisplayContext(mode="handheld", note=None)
    except Exception:
        pass
    return DisplayContext(mode="unknown", note=None)


def build_context_snapshot(app: Optional[AppContext] = None) -> dict[str, Any]:
    power = detect_power_context()
    display = detect_display_context()
    app_ctx = app or AppContext(app_id=None, app_name=None, running=False)
    return {
        "power": {
            "source": power.source,
            "online": power.online,
            "battery_percent": power.battery_percent,
            "status": power.status,
        },
        "app": {
            "app_id": app_ctx.app_id,
            "app_name": app_ctx.app_name,
            "running": app_ctx.running,
        },
        "display": {
            "mode": display.mode,
            "note": display.note,
        },
    }
