from __future__ import annotations

import glob
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from .constants import DEFAULT_CEILING_TDP_W, DEFAULT_FLOOR_TDP_W, GPU_CLOCK_LEVEL_PATH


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


_POWER_CAP_CACHE: Optional[list[Path]] = None


def _find_power_cap_paths() -> list[Path]:
    # Typical Steam Deck/amdgpu hwmon locations, but discover dynamically.
    # Cached for the process lifetime: sysfs layout does not change at runtime.
    global _POWER_CAP_CACHE
    if _POWER_CAP_CACHE is not None:
        return _POWER_CAP_CACHE
    candidates: list[Path] = []
    patterns = [
        "/sys/class/drm/card*/device/hwmon/hwmon*/power1_cap",
        "/sys/class/drm/card*/device/hwmon/hwmon*/power2_cap",
        "/sys/class/hwmon/hwmon*/power1_cap",
    ]
    seen = set()
    for pat in patterns:
        for p in glob.glob(pat):
            if p not in seen:
                seen.add(p)
                candidates.append(Path(p))
    # Prefer power1_cap paths first when both present.
    candidates.sort(key=lambda p: ("power1_cap" not in p.name, str(p)))
    _POWER_CAP_CACHE = candidates
    return candidates


class PowerController:
    """Best-effort power cap controller.

    Writes are bounded and best-effort. On non-Deck systems (or without root/sysfs access),
    operations return ok=False with details and never raise into orchestration.
    """

    def __init__(self) -> None:
        self.last_requested_tdp_w: Optional[float] = None
        self.last_applied_tdp_w: Optional[float] = None
        self.last_method: str = "none"
        self._capabilities_cache: Optional[dict] = None
        self._original_caps: dict[str, str] = {}
        self._original_gpu_level: Optional[str] = None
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
        gpu_level = _read_text(Path(GPU_CLOCK_LEVEL_PATH))
        if gpu_level:
            self._original_gpu_level = gpu_level
        self._originals_captured = True
        self._capabilities_cache = None

    def capabilities(self) -> dict:
        if self._capabilities_cache is not None:
            return dict(self._capabilities_cache)
        cap_paths = _find_power_cap_paths()
        self._capabilities_cache = {
            "can_write_sysfs_caps": len(cap_paths) > 0 and os.access(cap_paths[0], os.W_OK),
            "cap_paths": [str(p) for p in cap_paths],
            "gpu_clock_level_path": GPU_CLOCK_LEVEL_PATH,
            "can_write_gpu_clock_level": os.path.exists(GPU_CLOCK_LEVEL_PATH) and os.access(GPU_CLOCK_LEVEL_PATH, os.W_OK),
            "original_caps_captured": bool(self._original_caps),
        }
        return dict(self._capabilities_cache)

    def apply_tdp(self, tdp_w: float, floor_w: float = DEFAULT_FLOOR_TDP_W, ceiling_w: float = DEFAULT_CEILING_TDP_W) -> PowerApplyResult:
        clamped = _clamp_tdp(tdp_w, floor_w, ceiling_w)
        self.last_requested_tdp_w = clamped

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
            return PowerApplyResult(False, None, "unavailable", "No amdgpu/sysfs power cap paths found")

        self._capture_originals(cap_paths)

        # amdgpu power*_cap expects microwatts on most systems.
        microwatts = str(int(round(clamped * 1_000_000)))
        wrote_any = False
        errors: list[str] = []
        for p in cap_paths:
            ok, detail = _write_text(p, microwatts)
            if ok:
                wrote_any = True
            else:
                errors.append(f"{p}: {detail}")

        if wrote_any:
            self.last_applied_tdp_w = clamped
            self.last_method = "sysfs_power_cap"
            detail = "Applied to sysfs power cap(s)"
            if errors:
                detail += f" with partial errors: {'; '.join(errors[:2])}"
            return PowerApplyResult(True, clamped, "sysfs_power_cap", detail)

        self.last_applied_tdp_w = None
        self.last_method = "sysfs_power_cap"
        return PowerApplyResult(False, None, "sysfs_power_cap", "; ".join(errors[:3]) if errors else "Failed to write power caps")

    def set_gpu_performance_level(self, level: str) -> Tuple[bool, str]:
        # Conservative helper; callers should use sparingly (AC/perf scenarios) and restore.
        allowed = {"auto", "low", "high", "manual", "profile_peak"}
        if level not in allowed:
            return False, f"Unsupported level: {level}"
        path = Path(GPU_CLOCK_LEVEL_PATH)
        if not path.exists():
            return False, "GPU performance level path unavailable"
        return _write_text(path, level)

    def restore_defaults(self, safe_tdp_w: Optional[float] = None) -> PowerApplyResult:
        # Best-effort restore: restore captured sysfs values when available, otherwise GPU auto.
        gpu_level = self._original_gpu_level or "auto"
        gpu_path = Path(GPU_CLOCK_LEVEL_PATH)
        gpu_detail = "GPU level unchanged"
        if gpu_path.exists():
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
