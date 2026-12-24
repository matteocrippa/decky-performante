from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from .constants import DEFAULT_TARGET_FPS, LIVE_EVAL_INTERVAL_SECONDS, MAX_DIAGNOSTICS, MIN_APPLY_INTERVAL_SECONDS, PLUGIN_VERSION
from .context import AppContext, build_context_snapshot
from .persistence import SettingsStore, profile_key
from .power import PowerController
from .render import get_render_presets, recommend_render_preset
from .telemetry import TelemetryProvider
from .tuning import Tuner


EmitFn = Callable[[str, dict], Awaitable[None]]

ALLOWED_SETTING_KEYS = {
    "floor_tdp_w",
    "ac_ceiling_tdp_w",
    "battery_ceiling_tdp_w",
    "ac_default_manual_tdp_w",
    "battery_default_manual_tdp_w",
    "aggressiveness",
    "restore_on_game_exit",
    "telemetry_enabled",
    "telemetry_path",
    "telemetry_format",
    "telemetry_stale_seconds",
    "render_preset",
    "pause_below_battery_percent",
}


@dataclass
class OrchestratorState:
    phase: str = "idle"  # idle, applying, tuning, verified, limited_telemetry, reverted, cancelled, error
    message: str = "Idle"
    enabled: bool = False
    manual_enabled: bool = False
    manual_tdp_w: float = 12.0
    target_fps: int = DEFAULT_TARGET_FPS
    applied_tdp_w: Optional[float] = None
    profile_key: Optional[str] = None
    last_error: Optional[str] = None
    last_context: dict = field(default_factory=dict)
    telemetry: dict = field(default_factory=dict)


class Orchestrator:
    def __init__(self, settings: SettingsStore, emit: EmitFn):
        self.settings = settings
        self._emit = emit
        self.power = PowerController()
        self.telemetry = TelemetryProvider()
        self.tuner = Tuner(self.power, self.telemetry)

        self.state = OrchestratorState()
        self._app = AppContext(app_id=None, app_name=None, running=False)
        self._task: Optional[asyncio.Task] = None
        self._cancel_requested = False
        self._last_apply_ts = 0.0
        self._lock = asyncio.Lock()
        self._last_emitted_sig: Optional[tuple] = None
        self._wake_event = asyncio.Event()
        self._bg_tasks: set[asyncio.Task] = set()
        self._last_progress_emit_ts = 0.0
        self._intent_gen = 0
        self._diagnostics: deque[dict] = deque(maxlen=MAX_DIAGNOSTICS)
        self._restored_for_idle = False
        self._consecutive_tune_failures = 0

    def _invalidate_intent(self) -> None:
        self._intent_gen += 1
        self._cancel_requested = True

    def _diag(self, kind: str, **details: Any) -> None:
        self._diagnostics.append({
            "ts": int(time.time()),
            "kind": kind,
            "details": details,
        })

    def _configure_telemetry(self) -> None:
        cfg = self.settings.get_tuning_config()
        self.telemetry.configure(cfg)
        self._diag("telemetry", status=self.telemetry.status())

    def _is_idle_context(self, ctx: dict) -> bool:
        app = ctx.get("app") or {}
        return not bool(app.get("running")) or not bool(app.get("app_id"))

    async def start(self) -> None:
        cfg = self.settings.get_tuning_config()
        self.state.enabled = bool(cfg.get("enabled", False))
        self.state.manual_enabled = bool(cfg.get("manual_enabled", False))
        self.state.manual_tdp_w = float(cfg.get("manual_tdp_w", 12.0))
        self.state.target_fps = int(cfg.get("target_fps", DEFAULT_TARGET_FPS))
        self._configure_telemetry()
        self.state.telemetry = self.telemetry.status()
        self.state.last_context = build_context_snapshot(self._app)
        self._ensure_task()

    async def stop(self) -> None:
        self._cancel_requested = True
        self._wake_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        self._task = None
        pending = [t for t in list(self._bg_tasks) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()
        # Best-effort restore on unload/stop.
        try:
            self.power.restore_defaults()
        except Exception:
            pass
        self.state.phase = "idle"
        self.state.message = "Stopped"
        await self._emit_status(force=True)

    def _wake(self) -> None:
        self._wake_event.set()

    def _ensure_task(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._run_loop(), name="deckpilot-orchestrator")

    def _cancel_check(self) -> bool:
        return self._cancel_requested

    def _context_key(self, ctx: dict, target_fps: Optional[int] = None) -> str:
        return profile_key(
            (ctx.get("app") or {}).get("app_id"),
            (ctx.get("power") or {}).get("source", "unknown"),
            (ctx.get("display") or {}).get("mode", "unknown"),
            int(target_fps or self.state.target_fps),
        )

    async def _apply_manual(self, ctx: dict, key: str, tdp_w: Optional[float] = None) -> tuple[bool, str, Optional[float]]:
        if self._is_idle_context(ctx):
            return False, "No game running; manual TDP paused", None
        cfg = self.settings.get_tuning_config()
        power_source = (ctx.get("power") or {}).get("source", "unknown")
        floor_w, ceiling_w = self.tuner.bounds_for_context(cfg, power_source)

        profile = self.settings.get_profile(key)
        if tdp_w is None and profile and profile.get("manual") and profile.get("tdp_w") is not None:
            tdp_w = float(profile["tdp_w"])
        if tdp_w is None:
            default_key = "ac_default_manual_tdp_w" if power_source == "ac" else "battery_default_manual_tdp_w"
            tdp_w = float(cfg.get(default_key, cfg.get("manual_tdp_w", 12.0)))

        # Hardware write intentionally happens outside the control lock.
        apply_res = self.power.apply_tdp(tdp_w, floor_w=floor_w, ceiling_w=ceiling_w)

        async with self._lock:
            if not apply_res.ok:
                self.state.last_error = apply_res.detail
                return False, apply_res.detail, None

            applied = apply_res.applied_tdp_w if apply_res.applied_tdp_w is not None else tdp_w
            self.settings.set_profile(key, {
                "tdp_w": applied,
                "manual": True,
                "status": "manual",
                "reason": "Manual TDP override",
                "target_fps": self.state.target_fps,
                "power_source": power_source,
                "display_mode": (ctx.get("display") or {}).get("mode", "unknown"),
                "app_id": (ctx.get("app") or {}).get("app_id"),
                "app_name": (ctx.get("app") or {}).get("app_name"),
                "render_preset": cfg.get("render_preset", "auto"),
                "updated_at": int(time.time()),
            }, save=True)

            self.state.applied_tdp_w = applied
            self.state.profile_key = key
            self.state.manual_tdp_w = float(applied)
            self.state.phase = "manual"
            self.state.message = f"Manual TDP applied: {applied:g} W"
            self.state.last_error = None
        return True, apply_res.detail, applied

    async def _live_adjust(self, key: str, target_fps: int, power_source: str) -> None:
        intent_gen = self._intent_gen
        cfg = self.settings.get_tuning_config()
        floor_w, ceiling_w = self.tuner.bounds_for_context(cfg, power_source)
        tune_profile = self.tuner.profile_for_settings(cfg)

        window = await self.telemetry.sample_window(
            target_fps,
            settle_seconds=min(2.0, float(tune_profile["settle_s"])),
            sample_seconds=min(5.0, float(tune_profile["sample_s"])),
            cancel_check=self._cancel_check,
        )
        if self._intent_gen != intent_gen or self._cancel_requested:
            return
        if not window.valid:
            self._diag("live_adjust_skipped", reason=window.reason, profile_key=key)
            return

        async with self._lock:
            if self._intent_gen != intent_gen or self.state.profile_key != key or not self.state.enabled:
                return
            current = self.state.applied_tdp_w
            if current is None:
                profile = self.settings.get_profile(key)
                current = float(profile["tdp_w"]) if profile and profile.get("tdp_w") is not None else None
            if current is None:
                return

            new_tdp = current
            reason = "no_change"
            if window.target_met and window.stable_headroom:
                new_tdp = max(floor_w, current - max(0.25, float(tune_profile["step_down_w"]) / 2))
                reason = "headroom"
            elif not window.target_met:
                new_tdp = min(ceiling_w, current + float(tune_profile["step_up_w"]))
                reason = "miss"

            if abs(new_tdp - current) < 0.24:
                self._diag("live_adjust_skipped", reason=reason, profile_key=key, tdp_w=current)
                return

            apply_res = self.power.apply_tdp(new_tdp, floor_w=floor_w, ceiling_w=ceiling_w)
            if not apply_res.ok:
                self._diag("live_adjust_failed", reason=apply_res.detail, profile_key=key)
                return

            applied = apply_res.applied_tdp_w if apply_res.applied_tdp_w is not None else new_tdp
            self.state.applied_tdp_w = applied
            self.state.phase = "verified"
            self.state.message = f"Live adjust ({reason}): {applied:g} W"
            self.state.last_error = None
            self._last_apply_ts = time.monotonic()
            self.settings.merge_profile(key, {
                "tdp_w": applied,
                "status": "verified",
                "reason": f"live_adjust_{reason}",
                "updated_at": int(time.time()),
            })
            self._diag("live_adjust", reason=reason, profile_key=key, tdp_w=applied, window=_live_window_dict(window))
            await self._emit_status(force=True)

    def get_profiles(self) -> list[dict]:
        return self.settings.list_profiles()

    def get_settings(self) -> dict:
        return self.settings.get_tuning_config()

    def get_diagnostics(self) -> list[dict]:
        return list(self._diagnostics)

    async def test_telemetry(self, seconds: float = 3.0) -> dict:
        self._configure_telemetry()
        result = await self.telemetry.test_source(
            self.state.target_fps,
            sample_seconds=seconds,
            cancel_check=self._cancel_check,
        )
        async with self._lock:
            self.state.telemetry = self.telemetry.status()
            self._diag("telemetry_test", ok=result.get("ok"), window=result.get("window"))
            await self._emit_status()
        return result

    def get_render_presets(self) -> list[dict]:
        return get_render_presets()

    def get_render_recommendation(self) -> dict:
        ctx = self.state.last_context or build_context_snapshot(self._app)
        return recommend_render_preset(ctx)

    def get_snapshot(self) -> dict:
        return {
            "status": self.status(),
            "settings": self.get_settings(),
            "profiles": self.get_profiles(),
            "diagnostics": self.get_diagnostics(),
            "render_presets": self.get_render_presets(),
            "render_recommendation": self.get_render_recommendation(),
        }

    def _sanitize_settings_patch(self, patch: dict) -> dict:
        clean: dict[str, Any] = {}
        float_keys = {
            "floor_tdp_w": (3.0, 30.0),
            "ac_ceiling_tdp_w": (3.0, 30.0),
            "battery_ceiling_tdp_w": (3.0, 30.0),
            "ac_default_manual_tdp_w": (3.0, 30.0),
            "battery_default_manual_tdp_w": (3.0, 30.0),
            "telemetry_stale_seconds": (1.0, 60.0),
        }
        bool_keys = {"restore_on_game_exit", "telemetry_enabled"}
        str_keys = {
            "aggressiveness": {"gentle", "balanced", "aggressive"},
            "telemetry_format": {"auto", "jsonl", "mangohud_csv"},
            "render_preset": {p["id"] for p in get_render_presets()},
        }
        for key in ALLOWED_SETTING_KEYS:
            if key not in patch:
                continue
            value = patch[key]
            if key in float_keys:
                low, high = float_keys[key]
                try:
                    clean[key] = min(high, max(low, float(value)))
                except (TypeError, ValueError):
                    continue
            elif key in bool_keys:
                clean[key] = bool(value)
            elif key in str_keys:
                candidate = str(value)
                if candidate in str_keys[key]:
                    clean[key] = candidate
            elif key == "telemetry_path":
                clean[key] = str(value or "")
        return clean

    async def update_settings(self, patch: dict) -> dict:
        clean = self._sanitize_settings_patch(patch or {})
        async with self._lock:
            if not clean:
                return self.status()
            merged = self.settings.get_tuning_config()
            merged.update(clean)
            floor = float(merged.get("floor_tdp_w", 4.0))
            merged["ac_ceiling_tdp_w"] = max(floor, float(merged.get("ac_ceiling_tdp_w", 15.0)))
            merged["battery_ceiling_tdp_w"] = max(floor, float(merged.get("battery_ceiling_tdp_w", 15.0)))
            clean["ac_ceiling_tdp_w"] = merged["ac_ceiling_tdp_w"]
            clean["battery_ceiling_tdp_w"] = merged["battery_ceiling_tdp_w"]
            self.settings.update(clean)
            if "render_preset" in clean and self.state.profile_key:
                self.settings.merge_profile(self.state.profile_key, {"render_preset": clean["render_preset"]})
            telemetry_keys = {"telemetry_enabled", "telemetry_path", "telemetry_format", "telemetry_stale_seconds"}
            if telemetry_keys.intersection(clean):
                self._configure_telemetry()
                self.state.telemetry = self.telemetry.status()
            if clean.get("restore_on_game_exit") is False:
                self._restored_for_idle = False
            self._diag("settings_updated", keys=sorted(clean))
            await self._emit_status()
        self._wake()
        return self.status()

    async def delete_profile(self, key: str) -> dict:
        async with self._lock:
            removed = self.settings.delete_profile(str(key))
            if self.state.profile_key == key:
                self.state.profile_key = None
                self.state.applied_tdp_w = None
            self._diag("profile_deleted", key=key, removed=removed)
            await self._emit_status()
        self._wake()
        return {"ok": removed, "key": key}

    async def rename_profile(self, key: str, name: str) -> dict:
        async with self._lock:
            profile = self.settings.rename_profile(str(key), str(name))
            if profile and self.state.profile_key == key:
                ctx = self.state.last_context
                if isinstance(ctx.get("app"), dict):
                    ctx["app"]["app_name"] = str(name)
            self._diag("profile_renamed", key=key, name=name, ok=profile is not None)
            await self._emit_status()
        return {"ok": profile is not None, "key": key, "profile": profile}

    async def apply_profile(self, key: str) -> dict:
        profile = self.settings.get_profile(str(key))
        if not profile or profile.get("tdp_w") is None:
            return {"ok": False, "reason": "Profile not found"}
        ctx = build_context_snapshot(self._app)
        current_key = self._context_key(ctx)
        current_parts = current_key.split("|")
        profile_parts = str(key).split("|")
        if len(profile_parts) < 4 or profile_parts[0] != current_parts[0] or profile_parts[1] != current_parts[1] or profile_parts[2] != current_parts[2]:
            return {"ok": False, "reason": "Profile belongs to another game/power/display context"}
        tdp = float(profile["tdp_w"])
        target = int(profile.get("target_fps", self.state.target_fps))
        async with self._lock:
            if target != self.state.target_fps:
                self.state.target_fps = target
            self.state.manual_enabled = True
            self.state.manual_tdp_w = tdp
            target_key = self._context_key(ctx, target)

        ok, detail, applied = await self._apply_manual(ctx, target_key, tdp_w=tdp)

        async with self._lock:
            self._diag("profile_applied", key=key, tdp_w=applied, ok=ok, detail=detail)
            await self._emit_status(force=True)
        self._wake()
        return {"ok": ok, "key": key, "tdp_w": applied}

    async def _restore_idle(self, reason: str) -> bool:
        cfg = self.settings.get_tuning_config()
        if not bool(cfg.get("restore_on_game_exit", True)):
            return False
        async with self._lock:
            if self._restored_for_idle and self.state.phase == "restored_idle":
                return True
            try:
                result = self.power.restore_defaults()
                detail = result.detail
            except Exception as e:
                detail = str(e)
            self.state.phase = "restored_idle"
            self.state.message = f"Restored defaults ({reason})"
            self.state.applied_tdp_w = None
            self.state.profile_key = None
            self.state.last_error = None
            self._restored_for_idle = True
            self._diag("restored_idle", reason=reason, detail=detail)
            await self._emit_status()
            return True

    async def _pause_for_battery(self, ctx: dict) -> bool:
        power = ctx.get("power") or {}
        if power.get("source") != "battery":
            return False
        percent = power.get("battery_percent")
        threshold = float(self.settings.get_tuning_config().get("pause_below_battery_percent", 10))
        if percent is None or float(percent) > threshold:
            return False
        async with self._lock:
            if self.state.phase == "paused_low_battery" and self.state.profile_key is None:
                return True
            self.state.phase = "paused_low_battery"
            self.state.message = f"Paused: battery at {float(percent):g}% (threshold {threshold:g}%)"
            self.state.applied_tdp_w = None
            self.state.profile_key = None
        try:
            self.power.restore_defaults()
        except Exception:
            pass
        self._diag("paused_low_battery", percent=float(percent), threshold=threshold)
        return True

    async def _handle_idle_context(self, ctx: dict, reason: str = "no game") -> bool:
        if not self._is_idle_context(ctx):
            return False
        if await self._restore_idle(reason):
            return True
        async with self._lock:
            self.state.last_context = ctx
            self.state.applied_tdp_w = None
            self.state.profile_key = None
            self.state.last_error = None
            if self.state.phase != "idle_no_game":
                self.state.phase = "idle_no_game"
                self.state.message = "No game running; idle"
                await self._emit_status()
        return True

    def _status_signature(self, payload: dict) -> tuple:
        ctx = payload.get("context") or {}
        power = ctx.get("power") or {}
        display = ctx.get("display") or {}
        app = ctx.get("app") or {}
        tel = payload.get("telemetry") or {}
        last_window = tel.get("last_window") or {}
        return (
            payload.get("phase"),
            payload.get("message"),
            payload.get("enabled"),
            payload.get("manual_enabled"),
            payload.get("manual_tdp_w"),
            payload.get("target_fps"),
            payload.get("applied_tdp_w"),
            payload.get("profile_key"),
            payload.get("last_error"),
            power.get("source"),
            power.get("battery_percent"),
            display.get("mode"),
            app.get("app_id"),
            app.get("running"),
            tel.get("mode"),
            tel.get("available"),
            tel.get("detail"),
            last_window.get("valid"),
            last_window.get("reason"),
        )

    async def _emit_status(self, extra: Optional[dict] = None, force: bool = False) -> None:
        # Omit static capabilities from streamed events to reduce IPC/serialization overhead.
        payload = self.status(include_caps=False)
        if extra:
            payload.update(extra)
        sig = self._status_signature(payload)
        if not force and sig == self._last_emitted_sig:
            return
        self._last_emitted_sig = sig
        await self._emit("deckpilot_status", payload)

    def status(self, include_caps: bool = True) -> dict:
        payload = {
            "version": PLUGIN_VERSION,
            "phase": self.state.phase,
            "message": self.state.message,
            "enabled": self.state.enabled,
            "manual_enabled": self.state.manual_enabled,
            "manual_tdp_w": self.state.manual_tdp_w,
            "target_fps": self.state.target_fps,
            "applied_tdp_w": self.state.applied_tdp_w,
            "profile_key": self.state.profile_key,
            "last_error": self.state.last_error,
            "context": self.state.last_context,
            "telemetry": self.telemetry.status(),
        }
        if include_caps:
            payload["power_capabilities"] = self.power.capabilities()
        return payload

    async def set_enabled(self, enabled: bool) -> dict:
        async with self._lock:
            new_enabled = bool(enabled)
            if self.state.enabled == new_enabled:
                self.state.message = "Enabled; evaluating context/profile" if new_enabled else "Disabled"
                await self._emit_status()
                return self.status()

            self.state.enabled = new_enabled
            self.settings.update({"enabled": self.state.enabled})
            self._intent_gen += 1
            if self.state.enabled:
                self._cancel_requested = False
                self.state.phase = "applying"
                self.state.message = "Enabled; evaluating context/profile"
                self.state.profile_key = None
                self.state.last_error = None
                self._ensure_task()
            else:
                # Cooperatively stop in-flight tune to avoid wasted work/stale applies.
                self._cancel_requested = True
                self.state.phase = "idle"
                self.state.message = "Disabled by user"
                self.state.last_error = None
                if not self.state.manual_enabled:
                    self.state.profile_key = None
                    self.state.applied_tdp_w = None
                    try:
                        self.power.restore_defaults()
                    except Exception:
                        pass
            await self._emit_status(force=True)
        self._wake()
        return self.status()

    async def set_target_fps(self, target_fps: int) -> dict:
        async with self._lock:
            target = int(target_fps)
            if self.state.target_fps == target:
                return self.status()
            # Cancel in-flight tune so we don't waste work/apply stale result for old target.
            self._invalidate_intent()
            self.state.target_fps = target
            self.settings.update({"target_fps": self.state.target_fps})
            self.state.message = f"Target FPS set to {self.state.target_fps}"
            self.state.profile_key = None  # force re-eval for new target
            if self.state.enabled:
                self.state.phase = "applying"
                self._ensure_task()
            await self._emit_status(force=True)
        self._wake()
        return self.status()

    async def update_app_context(self, app_id: Optional[str], app_name: Optional[str], running: bool) -> dict:
        new_app = AppContext(app_id=str(app_id) if app_id is not None else None, app_name=app_name, running=bool(running))
        # Read context outside lock; power/display may have changed even if app fields are the same.
        ctx = build_context_snapshot(new_app)
        async with self._lock:
            unchanged = (
                self._app.app_id == new_app.app_id
                and self._app.app_name == new_app.app_name
                and bool(self._app.running) == bool(new_app.running)
                and self.state.last_context == ctx
            )
            self._app = new_app
            self.state.last_context = ctx
            if unchanged:
                return self.status()
            # Context change invalidates active profile mapping; cancel in-flight tune if any.
            self._invalidate_intent()
            self.state.profile_key = None
            if self.state.manual_enabled:
                self._ensure_task()
            await self._emit_status()
        self._wake()
        return self.status()

    async def trigger_tune(self) -> dict:
        async with self._lock:
            # Cancel any in-flight tune; next tick will start a fresh evaluation.
            self._invalidate_intent()
            self.state.profile_key = None
            self.state.phase = "applying" if self.state.enabled else "idle"
            self.state.message = "Manual tune requested"
        self._ensure_task()
        self._wake()
        await self._emit_status(force=True)
        return self.status()

    async def reset_current_profile(self) -> dict:
        async with self._lock:
            app_snapshot = self._app
            target_fps = self.state.target_fps

        # Always read fresh context so power/display-dependent key is correct.
        ctx = build_context_snapshot(app_snapshot)
        key = profile_key(
            (ctx.get("app") or {}).get("app_id"),
            (ctx.get("power") or {}).get("source", "unknown"),
            (ctx.get("display") or {}).get("mode", "unknown"),
            target_fps,
        )
        removed = self.settings.reset_profile(key)

        async with self._lock:
            self.state.last_context = ctx
            self.state.profile_key = None
            self.state.applied_tdp_w = None
            self.state.last_error = None
            self._invalidate_intent()
            self.state.message = "Profile reset" if removed else "No profile to reset"
            if self.state.enabled:
                self.state.phase = "applying"
                self._ensure_task()
            await self._emit_status()
        self._wake()
        return self.status()

    async def set_manual_mode(self, enabled: bool) -> dict:
        enabled = bool(enabled)
        ctx = build_context_snapshot(self._app)
        key = self._context_key(ctx)
        restore_now = False

        async with self._lock:
            if self.state.manual_enabled == enabled:
                return self.status()

            self.state.manual_enabled = enabled
            self.settings.update({"manual_enabled": enabled})
            self._invalidate_intent()
            self.state.profile_key = None

            if enabled:
                apply_now = not self._is_idle_context(ctx)
                self.state.phase = "applying" if apply_now else "idle_no_game"
                self.state.message = "Applying manual TDP override" if apply_now else "Manual mode enabled; waiting for a game"
                self.state.last_error = None
                if apply_now:
                    self._ensure_task()
            else:
                self.state.applied_tdp_w = None
                self.state.phase = "applying" if self.state.enabled else "idle"
                self.state.message = "Manual override disabled"
                self.state.last_error = None
                apply_now = False
                if not self.state.enabled:
                    restore_now = True
                else:
                    self._ensure_task()

            await self._emit_status(force=True)

        if enabled and apply_now:
            ok, detail, _ = await self._apply_manual(ctx, key)
            if not ok:
                async with self._lock:
                    self.state.phase = "reverted"
                    self.state.message = f"Manual apply failed: {detail}"
                    self.state.last_error = detail
                await self._emit_status(force=True)
        elif not enabled and restore_now:
            try:
                self.power.restore_defaults()
            except Exception:
                pass
        self._wake()
        return self.status()

    async def set_manual_tdp(self, tdp_w: float) -> dict:
        tdp = max(3.0, min(30.0, float(tdp_w)))
        ctx = build_context_snapshot(self._app)
        async with self._lock:
            self.state.manual_tdp_w = tdp
            self.settings.update({"manual_tdp_w": tdp})
            if not self.state.manual_enabled:
                await self._emit_status()
                return self.status()
            if self._is_idle_context(ctx):
                self.state.phase = "idle_no_game"
                self.state.message = "Manual TDP saved; waiting for a game"
                self.state.last_error = None
                await self._emit_status(force=True)
                return self.status()
            key = self._context_key(ctx)

        ok, detail, _ = await self._apply_manual(ctx, key, tdp_w=tdp)
        if not ok:
            async with self._lock:
                self.state.phase = "reverted"
                self.state.message = f"Manual apply failed: {detail}"
                self.state.last_error = detail
        await self._emit_status(force=True)
        return self.status()

    async def _run_loop(self) -> None:
        try:
            while True:
                await self._tick()
                async with self._lock:
                    enabled = self.state.enabled
                    manual_enabled = self.state.manual_enabled
                    phase = self.state.phase
                # Stop the background loop when settled and disabled to avoid idle CPU wakeups.
                if not enabled and not manual_enabled and phase in {"idle", "error", "idle_no_game"}:
                    return
                sleep_s = LIVE_EVAL_INTERVAL_SECONDS
                wake_task = asyncio.create_task(self._wake_event.wait())
                try:
                    await asyncio.wait({wake_task}, timeout=sleep_s)
                finally:
                    # Clear after wait so wakes during _tick() are not lost.
                    self._wake_event.clear()
                    if not wake_task.done():
                        wake_task.cancel()
                        await asyncio.gather(wake_task, return_exceptions=True)
        except asyncio.CancelledError:
            return
        except Exception as e:
            self.state.phase = "error"
            self.state.last_error = str(e)
            self.state.message = f"Orchestrator error: {e}"
            try:
                await self._emit_status(force=True)
            except Exception:
                pass
        finally:
            if self._task is asyncio.current_task():
                self._task = None

    async def _tick(self) -> None:
        async with self._lock:
            manual_enabled = self.state.manual_enabled
            manual_gen = self._intent_gen
            app_snapshot = self._app

            if manual_enabled:
                pass
            elif not self.state.enabled:
                # Fast path: disabled and already idle (no context/sysfs reads, no deep copies).
                if self.state.phase not in {"idle", "error"}:
                    self.state.phase = "idle"
                    self.state.message = "Disabled"
                    self.state.profile_key = None
                    await self._emit_status()
                return
            else:
                target_fps = self.state.target_fps
                intent_gen = manual_gen
                # Rate-limit apply attempts before doing context reads.
                if (time.monotonic() - self._last_apply_ts) < MIN_APPLY_INTERVAL_SECONDS and self.state.profile_key:
                    return

        if manual_enabled:
            ctx = build_context_snapshot(app_snapshot)
            if await self._handle_idle_context(ctx):
                return
            if await self._pause_for_battery(ctx):
                return
            key = self._context_key(ctx)
            self.telemetry.refresh_if_stale()
            async with self._lock:
                if not self.state.manual_enabled or self._intent_gen != manual_gen:
                    return
                self.state.last_context = ctx
                self.state.telemetry = self.telemetry.status()
                self._restored_for_idle = False
                if self.state.profile_key == key and self.state.phase == "manual":
                    await self._emit_status()
                    return

            ok, detail, _ = await self._apply_manual(ctx, key)
            if not ok:
                async with self._lock:
                    self.state.phase = "reverted"
                    self.state.message = f"Manual apply failed: {detail}"
                    self.state.last_error = detail
            await self._emit_status()
            return

        # Read context outside control lock (sysfs I/O) to keep RPCs responsive.
        ctx = build_context_snapshot(app_snapshot)
        if await self._handle_idle_context(ctx):
            return
        if await self._pause_for_battery(ctx):
            return
        power_source = (ctx.get("power") or {}).get("source", "unknown")
        display_mode = (ctx.get("display") or {}).get("mode", "unknown")
        app_id = (ctx.get("app") or {}).get("app_id")
        key = profile_key(app_id, power_source, display_mode, target_fps)

        self.telemetry.refresh_if_stale()
        live_adjust = False
        async with self._lock:
            if not self.state.enabled:
                if self.state.phase not in {"idle", "error"}:
                    self.state.phase = "idle"
                    self.state.message = "Disabled"
                    self.state.profile_key = None
                    await self._emit_status()
                return

            # A control action during context I/O invalidates this tick; do not clear its cancel flag.
            if self._intent_gen != intent_gen:
                return

            self._cancel_requested = False
            self.state.last_context = ctx
            self.state.telemetry = self.telemetry.status()
            self._restored_for_idle = False

            if self.state.profile_key == key and self.state.phase in {"verified", "applied_cached", "limited_telemetry"}:
                # Stable state: allow bounded live adjustment when telemetry is real.
                if self.telemetry.state.available and self.telemetry.state.mode == "frametime" and self.state.phase == "verified":
                    live_adjust = True
                await self._emit_status()
            else:
                self.state.phase = "tuning"
                self.state.message = "Evaluating/tuning for current context"
                target_fps = self.state.target_fps

        if live_adjust:
            await self._live_adjust(key, target_fps, power_source)
            return

        # Only fetch minimal settings and the specific cached profile when tuning may be needed.
        tuning_settings = self.settings.get_tuning_config()
        cached_profile = self.settings.get_profile(key)

        def emit_progress_sync(payload: dict) -> None:
            # Best-effort, rate-limited progress emission to avoid task/event spam.
            now_ts = time.monotonic()
            if (now_ts - self._last_progress_emit_ts) < 0.5:
                return
            self._last_progress_emit_ts = now_ts
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(self._emit("deckpilot_progress", payload))
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
            except Exception:
                pass

        result = await self.tuner.warm_start_or_tune(
            app_id=app_id,
            power_source=power_source,
            display_mode=display_mode,
            target_fps=target_fps,
            settings=tuning_settings,
            cached_profile=cached_profile,
            cancel_check=self._cancel_check,
            emit_progress=emit_progress_sync,
        )

        async with self._lock:
            self.state.telemetry = self.telemetry.status()
            self._diag(
                "tune_result",
                status=result.status,
                reason=result.reason,
                tdp_w=result.applied_tdp_w,
                profile_key=result.profile_key or key,
                telemetry=result.telemetry,
            )

            # Discard stale results silently if intent changed: a newer tick may already be committed.
            if self._intent_gen != intent_gen:
                return

            # Discard cancelled results for the current intent.
            if result.status == "cancelled" or self._cancel_requested:
                self.state.message = "Cancelled; awaiting next evaluation" if self.state.enabled else "Disabled"
                if not self.state.enabled:
                    self.state.phase = "idle"
                await self._emit_status()
                return

            if not self.state.enabled:
                self.state.phase = "idle"
                self.state.message = "Disabled"
                self.state.profile_key = None
                await self._emit_status()
                return

            expected_key = profile_key(
                (self.state.last_context.get("app") or {}).get("app_id"),
                (self.state.last_context.get("power") or {}).get("source", "unknown"),
                (self.state.last_context.get("display") or {}).get("mode", "unknown"),
                self.state.target_fps,
            )
            if expected_key != (result.profile_key or key):
                self.state.phase = "applying"
                self.state.message = "Context/target changed; re-evaluating"
                self.state.profile_key = None
                await self._emit_status()
                return

            # Commit rate-limit only for a real outcome, not stale/cancelled work.
            self._last_apply_ts = time.monotonic()

            if result.ok and result.applied_tdp_w is not None:
                self._consecutive_tune_failures = 0
                self.state.applied_tdp_w = result.applied_tdp_w
                self.state.profile_key = result.profile_key or key
                self.state.phase = result.status
                self.state.message = result.reason
                self.state.last_error = None
                # Persist profile when we have a concrete applied value.
                # set_profile skips the write when content is unchanged.
                self.settings.set_profile(self.state.profile_key, {
                    "tdp_w": result.applied_tdp_w,
                    "status": result.status,
                    "reason": result.reason,
                    "target_fps": self.state.target_fps,
                    "power_source": power_source,
                    "display_mode": display_mode,
                    "app_id": app_id,
                    "updated_at": int(time.time()),
                }, save=True)
            else:
                self._consecutive_tune_failures += 1
                self.state.last_error = result.reason
                self.state.phase = result.status or "reverted"
                self.state.message = result.reason
                # Revert to safe/default where possible.
                try:
                    self.power.restore_defaults()
                except Exception:
                    pass
                if self._consecutive_tune_failures >= 3:
                    self.state.enabled = False
                    self.state.profile_key = None
                    self.state.phase = "safe_mode"
                    self.state.message = "Safe mode: auto tuning disabled after repeated failures"
                    self.settings.update({"enabled": False})
                    self._consecutive_tune_failures = 0

            await self._emit_status()


def _live_window_dict(window: Any) -> Optional[dict]:
    if window is None:
        return None
    return {
        "valid": getattr(window, "valid", None),
        "reason": getattr(window, "reason", None),
        "sample_count": getattr(window, "sample_count", None),
        "avg_fps": getattr(window, "avg_fps", None),
        "avg_frametime_ms": getattr(window, "avg_frametime_ms", None),
        "jitter_score": getattr(window, "jitter_score", None),
        "target_met": getattr(window, "target_met", None),
        "stable_headroom": getattr(window, "stable_headroom", None),
    }
