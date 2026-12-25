from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from .constants import (
    AGGRESSIVENESS_PROFILES,
    DEFAULT_CEILING_TDP_W,
    DEFAULT_FLOOR_TDP_W,
    DEFAULT_TARGET_FPS,
    MAX_TUNE_SECONDS,
    MAX_TUNE_STEPS,
    VALID_WINDOWS_REQUIRED,
)
from .persistence import profile_key
from .power import PowerController
from .telemetry import TelemetryProvider


@dataclass
class TuneStepResult:
    step: int
    tdp_w: float
    status: str
    detail: str
    window: Optional[dict] = None


@dataclass
class TuneResult:
    ok: bool
    status: str
    reason: str
    applied_tdp_w: Optional[float]
    profile_key: Optional[str]
    steps: List[TuneStepResult] = field(default_factory=list)
    telemetry: Optional[dict] = None


class Tuner:
    def __init__(self, power: PowerController, telemetry: TelemetryProvider):
        self.power = power
        self.telemetry = telemetry

    def _bounds_for_context(self, settings: dict, power_source: str) -> tuple[float, float]:
        floor_w = float(settings.get("floor_tdp_w", DEFAULT_FLOOR_TDP_W))
        if power_source == "ac":
            ceiling_w = float(settings.get("ac_ceiling_tdp_w", DEFAULT_CEILING_TDP_W))
        else:
            ceiling_w = float(settings.get("battery_ceiling_tdp_w", DEFAULT_CEILING_TDP_W))
        # Hard safety guard: never below 3W or above 30W in scaffold.
        floor_w = max(3.0, min(floor_w, 30.0))
        ceiling_w = max(floor_w, min(ceiling_w, 30.0))
        return floor_w, ceiling_w

    def bounds_for_context(self, settings: dict, power_source: str) -> tuple[float, float]:
        return self._bounds_for_context(settings, power_source)

    def profile_for_settings(self, settings: dict) -> dict[str, float]:
        name = str(settings.get("aggressiveness", "balanced") or "balanced").lower()
        return AGGRESSIVENESS_PROFILES.get(name, AGGRESSIVENESS_PROFILES["balanced"])

    async def warm_start_or_tune(
        self,
        *,
        app_id: Optional[str],
        power_source: str,
        display_mode: str,
        target_fps: Optional[int],
        settings: dict,
        cached_profile: Optional[dict],
        cancel_check: Callable[[], bool],
        emit_progress: Callable[[dict], None],
    ) -> TuneResult:
        self.telemetry.refresh_if_stale()
        target = int(target_fps or settings.get("target_fps") or DEFAULT_TARGET_FPS)
        floor_w, ceiling_w = self._bounds_for_context(settings, power_source)
        profile = self.profile_for_settings(settings)
        key = profile_key(app_id, power_source, display_mode, target)
        telemetry_status = self.telemetry.status()

        cached = cached_profile if isinstance(cached_profile, dict) else None
        if cached and cached.get("tdp_w") is not None:
            cached_tdp = float(cached["tdp_w"])
            emit_progress({"phase": "warm_start", "profile_key": key, "tdp_w": cached_tdp})
            apply_res = self.power.apply_tdp(cached_tdp, floor_w=floor_w, ceiling_w=ceiling_w)
            if not apply_res.ok:
                return TuneResult(
                    False,
                    "reverted",
                    f"Failed to apply cached profile: {apply_res.detail}",
                    None,
                    key,
                    telemetry=telemetry_status,
                )
            # Verify if telemetry is available; otherwise accept cached profile conservatively.
            if self.telemetry.state.available and self.telemetry.state.mode != "limited":
                ok_windows = 0
                for i in range(VALID_WINDOWS_REQUIRED):
                    if cancel_check():
                        return TuneResult(False, "cancelled", "Cancelled during warm-start verification", cached_tdp, key, telemetry=self.telemetry.status())
                    win = await self.telemetry.sample_window(
                        target,
                        settle_seconds=profile["settle_s"],
                        sample_seconds=profile["sample_s"],
                        cancel_check=cancel_check,
                    )
                    if cancel_check():
                        return TuneResult(False, "cancelled", "Cancelled during warm-start verification", cached_tdp, key, telemetry=self.telemetry.status())
                    emit_progress({"phase": "verify", "profile_key": key, "tdp_w": cached_tdp, "step": i + 1, "window": _window_dict(win)})
                    if win.valid and win.target_met:
                        ok_windows += 1
                if ok_windows < VALID_WINDOWS_REQUIRED:
                    # Cached profile not verified; fall through to bounded search (if telemetry allows).
                    pass
                else:
                    return TuneResult(True, "verified", "Applied cached profile", cached_tdp, key, telemetry=self.telemetry.status())
            else:
                return TuneResult(
                    True,
                    "applied_cached",
                    "Applied cached profile (telemetry limited; verification skipped)",
                    cached_tdp,
                    key,
                    telemetry=telemetry_status,
                )

        # No valid cached path: bounded tuning/search requires reliable telemetry per PRD.
        if not self.telemetry.state.available or self.telemetry.state.mode == "limited":
            default_key = "ac_default_manual_tdp_w" if power_source == "ac" else "battery_default_manual_tdp_w"
            safe_tdp = min(ceiling_w, max(floor_w, float(settings.get(default_key, settings.get("manual_tdp_w", 12.0)))))
            emit_progress({"phase": "limited_telemetry", "profile_key": key, "tdp_w": safe_tdp})
            apply_res = self.power.apply_tdp(safe_tdp, floor_w=floor_w, ceiling_w=ceiling_w)
            if not apply_res.ok:
                return TuneResult(False, "reverted", f"Failed to apply safe default: {apply_res.detail}", None, key, telemetry=self.telemetry.status())
            return TuneResult(
                True,
                "limited_telemetry",
                "Telemetry limited/unavailable; applied conservative safe TDP without fine search",
                safe_tdp,
                key,
                telemetry=self.telemetry.status(),
            )

        # If a future validated telemetry source is present, run a bounded downward search.
        return await self._bounded_search(
            key=key,
            target_fps=target,
            floor_w=floor_w,
            ceiling_w=ceiling_w,
            profile=profile,
            cancel_check=cancel_check,
            emit_progress=emit_progress,
        )

    async def _bounded_search(
        self,
        *,
        key: str,
        target_fps: int,
        floor_w: float,
        ceiling_w: float,
        profile: dict[str, float],
        cancel_check: Callable[[], bool],
        emit_progress: Callable[[dict], None],
    ) -> TuneResult:
        start = time.monotonic()
        steps: List[TuneStepResult] = []
        low = floor_w
        high = ceiling_w
        best_passing: Optional[float] = None
        resolution = max(0.25, float(profile.get("step_down_w", 1.0)) / 2)

        for i in range(1, MAX_TUNE_STEPS + 1):
            if cancel_check():
                return TuneResult(False, "cancelled", "Cancelled during tuning", best_passing, key, steps=steps, telemetry=self.telemetry.status())
            if (time.monotonic() - start) > MAX_TUNE_SECONDS:
                break
            if (high - low) < resolution:
                break

            candidate = round((low + high) / 2, 2)
            apply_res = self.power.apply_tdp(candidate, floor_w=floor_w, ceiling_w=ceiling_w)
            if not apply_res.ok:
                steps.append(TuneStepResult(i, candidate, "apply_failed", apply_res.detail))
                break

            emit_progress({"phase": "tuning", "step": i, "tdp_w": candidate})
            win = await self.telemetry.sample_window(
                target_fps,
                settle_seconds=profile["settle_s"],
                sample_seconds=profile["sample_s"],
                cancel_check=cancel_check,
            )
            win_dict = _window_dict(win)
            if cancel_check():
                return TuneResult(False, "cancelled", "Cancelled during tuning sample", best_passing, key, steps=steps, telemetry=self.telemetry.status())

            if win.valid and win.target_met:
                best_passing = candidate
                high = candidate
                steps.append(TuneStepResult(i, candidate, "pass", "Target met; searching lower", window=win_dict))
            else:
                low = candidate
                steps.append(TuneStepResult(i, candidate, "fail", win.reason or "Target not met; raising floor", window=win_dict))

        if best_passing is not None:
            final_apply = self.power.apply_tdp(best_passing, floor_w=floor_w, ceiling_w=ceiling_w)
            if not final_apply.ok:
                return TuneResult(False, "reverted", f"Failed to apply best passing TDP: {final_apply.detail}", None, key, steps=steps, telemetry=self.telemetry.status())
            return TuneResult(True, "verified", "Found and applied best passing TDP", best_passing, key, steps=steps, telemetry=self.telemetry.status())

        return TuneResult(False, "reverted", "No verified passing TDP found within bounds/timeout", None, key, steps=steps, telemetry=self.telemetry.status())


def _window_dict(win: Any) -> Optional[dict]:
    if win is None:
        return None
    if isinstance(win, dict):
        return win
    return {
        "valid": getattr(win, "valid", None),
        "reason": getattr(win, "reason", None),
        "sample_count": getattr(win, "sample_count", None),
        "avg_fps": getattr(win, "avg_fps", None),
        "avg_frametime_ms": getattr(win, "avg_frametime_ms", None),
        "five_percent_low_fps": getattr(win, "five_percent_low_fps", None),
        "jitter_score": getattr(win, "jitter_score", None),
        "target_fps": getattr(win, "target_fps", None),
        "target_met": getattr(win, "target_met", None),
    }
