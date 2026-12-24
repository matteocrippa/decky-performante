from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from .constants import (
    AMDGPU_HWMON_ROOT,
    DEFAULT_CEILING_TDP_W,
    DEFAULT_FLOOR_TDP_W,
    DMI_ID_ROOT,
)


@dataclass
class PowerApplyResult:
    ok: bool
    applied_tdp_w: Optional[float]
    method: str
    detail: str


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return None


def _write_text(path: Path, value: str) -> Tuple[bool, str]:
    try:
        path.write_text(value, encoding="utf-8")
        return True, "ok"
    except Exception as e:
        return False, str(e)


def _clamp_tdp(tdp_w: float, floor_w: float, ceiling_w: float) -> float:
    return max(floor_w, min(ceiling_w, float(tdp_w)))


def is_deck_hardware(dmi_root: Optional[Path] = None) -> bool:
    """True only on Steam Deck-class hardware (Valve/Jupiter/Galileo DMI)."""
    root = dmi_root or Path(DMI_ID_ROOT)
    values = [
        (_read_text(root / name) or "").lower()
        for name in ("board_vendor", "sys_vendor", "product_name", "board_name")
    ]
    if "valve" in values or "steam deck" in " ".join(values):
        return True
    return any(value in ("jupiter", "galileo") for value in values)


def _gpu_clock_level_path(cap_path: Path) -> Path:
    # .../device/hwmon/hwmonN/power1_cap -> .../device/power_dpm_force_performance_level
    return cap_path.parents[2] / "power_dpm_force_performance_level"


def _discover_cap_paths(drm_root: Optional[Path] = None) -> list[Path]:
    root = drm_root or Path(AMDGPU_HWMON_ROOT)
    if not root.is_dir():
        return []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    cards = []
    for entry in entries:
        match = re.fullmatch(r"card(\d+)", entry.name)
        if match:
            cards.append((int(match.group(1)), entry / "device" / "hwmon"))
    cards.sort()
    for _index, hwmon_root in cards:
        if not hwmon_root.is_dir():
            continue
        for hwmon in sorted(hwmon_root.glob("hwmon*")):
            for name in ("power1_cap", "power2_cap"):
                cap = hwmon / name
                if cap.exists():
                    return [cap]
    return []


_POWER_CAP_CACHE: Optional[list[Path]] = None


def _find_power_cap_paths() -> list[Path]:
    # Cached for the process lifetime: sysfs layout does not change at runtime.
    global _POWER_CAP_CACHE
    if _POWER_CAP_CACHE is not None:
        return _POWER_CAP_CACHE
    candidates = _discover_cap_paths() if is_deck_hardware() else []
    _POWER_CAP_CACHE = candidates
    return candidates


def _node_limit_microwatts(cap_path: Path, suffix: str) -> Optional[int]:
    value = _read_text(cap_path.with_name(cap_path.name + suffix))
    if value and value.isdigit():
        return int(value)
    return None


def _clamp_microwatts(microwatts: int, cap_path: Path) -> int:
    low = _node_limit_microwatts(cap_path, "_min")
    high = _node_limit_microwatts(cap_path, "_max")
    if low is not None:
        microwatts = max(low, microwatts)
    if high is not None:
        microwatts = min(high, microwatts)
    return microwatts


class PowerController:
    """Best-effort power cap controller.

    Writes are bounded, clamped to hwmon node limits, and only performed on
    Steam Deck-class hardware. On unsupported hardware (or without root/sysfs
    access), operations return ok=False with details and never raise into
    orchestration.
    """

    def __init__(self) -> None:
        self.last_requested_tdp_w: Optional[float] = None
        self.last_applied_tdp_w: Optional[float] = None
        self.last_method: str = "none"
        self._capabilities_cache: Optional[dict] = None
        self._original_caps: dict[str, str] = {}
        self._original_gpu_level: Optional[str] = None
        self._gpu_level_path: Optional[Path] = None
        self._originals_captured = False

    def _capture_originals(self, cap_paths: list[Path]) -> None:
        if self._originals_captured:
            return
        caps: dict[str, str] = {}
        for path in cap_paths:
            value = _read_text(path)
            if value:
                caps[str(path)] = value
        if caps:
            self._original_caps = caps
        gpu_path = _gpu_clock_level_path(cap_paths[0])
        gpu_level = _read_text(gpu_path)
        if gpu_level:
            self._original_gpu_level = gpu_level
            self._gpu_level_path = gpu_path
        self._originals_captured = True
        self._capabilities_cache = None

    def capabilities(self) -> dict:
        if self._capabilities_cache is not None:
            return dict(self._capabilities_cache)
        is_deck = is_deck_hardware()
        cap_paths = _find_power_cap_paths()
        gpu_path = _gpu_clock_level_path(cap_paths[0]) if cap_paths else None
        self._capabilities_cache = {
            "is_deck_hardware": is_deck,
            "can_write_sysfs_caps": bool(cap_paths) and os.access(cap_paths[0], os.W_OK),
            "cap_paths": [str(p) for p in cap_paths],
            "gpu_clock_level_path": str(gpu_path) if gpu_path else None,
            "can_write_gpu_clock_level": bool(gpu_path and gpu_path.exists() and os.access(gpu_path, os.W_OK)),
            "original_caps_captured": bool(self._original_caps),
        }
        return dict(self._capabilities_cache)

    def apply_tdp(self, tdp_w: float, floor_w: float = DEFAULT_FLOOR_TDP_W, ceiling_w: float = DEFAULT_CEILING_TDP_W) -> PowerApplyResult:
        clamped = _clamp_tdp(tdp_w, floor_w, ceiling_w)
        self.last_requested_tdp_w = clamped

        if not is_deck_hardware():
            self.last_method = "unsupported_hardware"
            self.last_applied_tdp_w = None
            return PowerApplyResult(False, None, "unsupported_hardware", "Unsupported hardware: refusing to write power caps on non-Deck devices")

        # Skip redundant sysfs writes when already applied at the same target.
        if (
            self.last_method == "sysfs_power_cap"
            and self.last_applied_tdp_w is not None
            and abs(self.last_applied_tdp_w - clamped) < 0.01
        ):
            return PowerApplyResult(True, clamped, "sysfs_power_cap", "No-op (already applied)")

        cap_paths = _find_power_cap_paths()
        if not cap_paths:
            self.last_method = "unavailable"
            self.last_applied_tdp_w = None
            return PowerApplyResult(False, None, "unavailable", "No amdgpu sysfs power cap path found")

        self._capture_originals(cap_paths)

        # amdgpu power*_cap expects microwatts; clamp to the node's own min/max.
        requested_microwatts = int(round(clamped * 1_000_000))
        errors: list[str] = []
        applied_microwatts: Optional[int] = None
        for cap_path in cap_paths:
            target = _clamp_microwatts(requested_microwatts, cap_path)
            ok, detail = _write_text(cap_path, str(target))
            if ok:
                applied_microwatts = target
            else:
                errors.append(f"{cap_path}: {detail}")

        if applied_microwatts is not None:
            applied_w = round(applied_microwatts / 1_000_000, 3)
            self.last_applied_tdp_w = applied_w
            self.last_method = "sysfs_power_cap"
            detail = "Applied to sysfs power cap"
            if abs(applied_w - clamped) >= 0.01:
                detail += f" (node limits clamped {clamped:g} W to {applied_w:g} W)"
            if errors:
                detail += f" with errors: {'; '.join(errors[:2])}"
            return PowerApplyResult(True, applied_w, "sysfs_power_cap", detail)

        self.last_applied_tdp_w = None
        self.last_method = "sysfs_power_cap"
        return PowerApplyResult(False, None, "sysfs_power_cap", "; ".join(errors[:3]) if errors else "Failed to write power cap")

    def set_gpu_performance_level(self, level: str) -> Tuple[bool, str]:
        # Conservative helper; callers should use sparingly (AC/perf scenarios) and restore.
        allowed = {"auto", "low", "high", "manual", "profile_peak"}
        if level not in allowed:
            return False, f"Unsupported level: {level}"
        cap_paths = _find_power_cap_paths()
        if not cap_paths:
            return False, "GPU performance level path unavailable"
        path = _gpu_clock_level_path(cap_paths[0])
        if not path.exists():
            return False, "GPU performance level path unavailable"
        return _write_text(path, level)

    def restore_defaults(self, safe_tdp_w: Optional[float] = None) -> PowerApplyResult:
        # Best-effort restore: restore captured sysfs values when available, otherwise GPU auto.
        gpu_level = self._original_gpu_level or "auto"
        gpu_path = self._gpu_level_path
        if gpu_path is None:
            cap_paths = _find_power_cap_paths()
            gpu_path = _gpu_clock_level_path(cap_paths[0]) if cap_paths else None
        gpu_detail = "GPU level unchanged"
        if gpu_path is not None and gpu_path.exists():
            ok, detail = _write_text(gpu_path, gpu_level)
            gpu_detail = f"GPU level {'restored' if ok else 'restore failed'}: {detail}"

        if safe_tdp_w is not None:
            result = self.apply_tdp(safe_tdp_w, floor_w=DEFAULT_FLOOR_TDP_W, ceiling_w=DEFAULT_CEILING_TDP_W)
            if result.ok:
                result.detail = f"{result.detail}; {gpu_detail}"
            return result

        if self._original_caps:
            wrote_any = False
            errors: list[str] = []
            for path_str, original_value in self._original_caps.items():
                ok, detail = _write_text(Path(path_str), original_value)
                if ok:
                    wrote_any = True
                else:
                    errors.append(f"{path_str}: {detail}")
            self.last_applied_tdp_w = None
            self.last_method = "restore_original"
            detail = f"Restored original power caps; {gpu_detail}"
            if errors:
                detail += f"; errors: {'; '.join(errors[:2])}"
            return PowerApplyResult(wrote_any, None, "restore_original", detail)

        self.last_applied_tdp_w = None
        self.last_method = "restore"
        return PowerApplyResult(True, None, "restore", f"Best-effort restore ({gpu_detail}; no original caps captured)")
