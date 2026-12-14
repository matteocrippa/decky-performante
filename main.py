from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Optional

# Ensure bundled modules in py_modules/ are importable when running under Decky Loader.
_PLUGIN_DIR = Path(__file__).resolve().parent
_PY_MODULES = _PLUGIN_DIR / "py_modules"
if str(_PY_MODULES) not in sys.path:
    sys.path.insert(0, str(_PY_MODULES))

import decky  # type: ignore

from deckpilot.orchestrator import Orchestrator
from deckpilot.persistence import SettingsStore


class Plugin:
    """DeckPilot Decky backend (v0.1 scaffold).

    Exposes a small, stable RPC surface for the frontend and owns orchestration
    lifecycle (start/stop/restore). Hardware and telemetry integrations are
    best-effort and gated for safety.
    """

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        try:
            await decky.emit(event, payload)
        except Exception as e:
            try:
                decky.logger.warning(f"DeckPilot emit failed for {event}: {e}")
            except Exception:
                pass

    # ---- Frontend-callable methods ----

    async def get_status(self) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready", "enabled": False}
        return self.orchestrator.status()

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready", "enabled": bool(enabled)}
        decky.logger.info(f"DeckPilot set_enabled={enabled}")
        return await self.orchestrator.set_enabled(bool(enabled))

    async def set_target_fps(self, target_fps: int) -> dict[str, Any]:
        target = int(target_fps)
        if target not in (30, 40, 45, 50, 60):
            # Clamp to nearest reasonable bucket.
            target = min(60, max(30, target))
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready", "target_fps": target}
        decky.logger.info(f"DeckPilot set_target_fps={target}")
        return await self.orchestrator.set_target_fps(target)

    async def trigger_tune(self) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready"}
        decky.logger.info("DeckPilot manual tune requested")
        return await self.orchestrator.trigger_tune()

    async def set_manual_mode(self, enabled: bool) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready"}
        decky.logger.info(f"DeckPilot set_manual_mode={enabled}")
        return await self.orchestrator.set_manual_mode(bool(enabled))

    async def set_manual_tdp(self, tdp_w: float) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready"}
        try:
            tdp = float(tdp_w)
        except Exception:
            tdp = 12.0
        tdp = min(30.0, max(3.0, tdp))
        return await self.orchestrator.set_manual_tdp(tdp)

    async def get_profiles(self) -> list[dict[str, Any]]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return []
        return self.orchestrator.get_profiles()

    async def reset_current_profile(self) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready"}
        decky.logger.info("DeckPilot reset_current_profile")
        return await self.orchestrator.reset_current_profile()

    async def update_app_context(
        self,
        app_id: Optional[str] = None,
        app_name: Optional[str] = None,
        running: bool = False,
    ) -> dict[str, Any]:
        # Optional hook for frontend/other integrations to report app/game context.
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready"}
        return await self.orchestrator.update_app_context(app_id=app_id, app_name=app_name, running=running)

    async def get_settings(self) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {}
        return self.orchestrator.get_settings()

    async def get_snapshot(self) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {
                "status": {"phase": "uninitialized", "message": "Backend not ready"},
                "settings": {},
                "profiles": [],
                "diagnostics": [],
                "render_presets": [],
                "render_recommendation": {},
            }
        return self.orchestrator.get_snapshot()

    async def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"phase": "uninitialized", "message": "Backend not ready"}
        return await self.orchestrator.update_settings(patch)

    async def get_diagnostics(self) -> list[dict[str, Any]]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return []
        return self.orchestrator.get_diagnostics()

    async def test_telemetry(self, seconds: float = 3.0) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"ok": False, "reason": "Backend not ready"}
        try:
            duration = float(seconds)
        except Exception:
            duration = 3.0
        return await self.orchestrator.test_telemetry(min(10.0, max(0.5, duration)))

    async def get_render_presets(self) -> list[dict[str, Any]]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return []
        return self.orchestrator.get_render_presets()

    async def get_render_recommendation(self) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {}
        return self.orchestrator.get_render_recommendation()

    async def delete_profile(self, key: str) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"ok": False}
        return await self.orchestrator.delete_profile(str(key))

    async def rename_profile(self, key: str, name: str) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"ok": False}
        return await self.orchestrator.rename_profile(str(key), str(name))

    async def apply_profile(self, key: str) -> dict[str, Any]:
        if not hasattr(self, "orchestrator") or self.orchestrator is None:
            return {"ok": False}
        return await self.orchestrator.apply_profile(str(key))

    # ---- Lifecycle ----

    async def _main(self):
        settings_dir = (
            getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", None)
            or getattr(decky, "DECKY_PLUGIN_RUNTIME_DIR", None)
            or os.path.join(
                getattr(decky, "DECKY_USER_HOME", None) or os.path.expanduser("~"),
                ".config",
                "deckpilot",
            )
        )
        self.settings = SettingsStore(settings_dir)
        self.orchestrator = Orchestrator(self.settings, self._emit)
        await self.orchestrator.start()
        decky.logger.info("DeckPilot backend loaded (v0.1 scaffold)")

    async def _unload(self):
        try:
            decky.logger.info("DeckPilot backend unloading; restoring best-effort defaults")
            if hasattr(self, "orchestrator") and self.orchestrator:
                await self.orchestrator.stop()
        except Exception as e:
            try:
                decky.logger.error(f"DeckPilot unload error: {e}")
            except Exception:
                pass

    async def _uninstall(self):
        try:
            decky.logger.info("DeckPilot uninstall hook invoked")
            if hasattr(self, "orchestrator") and self.orchestrator:
                await self.orchestrator.stop()
        except Exception:
            pass

    async def _migration(self):
        try:
            decky.logger.info("DeckPilot migration hook: no migrations defined for v0.1")
            # Future: use decky.migrate_settings/runtime/logs as needed.
        except Exception:
            pass
