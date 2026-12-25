from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

import deckpilot.orchestrator as orch  # noqa: E402
import deckpilot.power as power_mod  # noqa: E402
from deckpilot.orchestrator import Orchestrator  # noqa: E402
from deckpilot.persistence import SettingsStore  # noqa: E402
from deckpilot.power import PowerApplyResult  # noqa: E402
from deckpilot.render import recommend_render_preset  # noqa: E402
from deckpilot.telemetry import (  # noqa: E402
    TelemetryFileReader,
    TelemetryProvider,
    analyze_frametimes_ms,
    discover_telemetry_file,
    mangohud_columns,
    parse_jsonl_sample,
    parse_mangohud_csv_sample,
)


class FakePower:
    def __init__(self) -> None:
        self.applied: list[float] = []
        self.restores = 0

    def apply_tdp(self, tdp_w: float, floor_w: float = 4, ceiling_w: float = 15) -> PowerApplyResult:
        self.applied.append(float(tdp_w))
        return PowerApplyResult(True, float(tdp_w), "fake", "ok")

    def restore_defaults(self, safe_tdp_w: float | None = None) -> PowerApplyResult:
        self.restores += 1
        return PowerApplyResult(True, None, "restore", "ok")

    def capabilities(self) -> dict:
        return {"can_write_sysfs_caps": True}

    def set_gpu_performance_level(self, level: str):
        return True, "ok"


async def noop_emit(_event: str, _payload: dict) -> None:
    return None


def context(app_id=None, running=True, power_source="battery", display_mode="handheld") -> dict:
    return {
        "power": {"source": power_source, "online": power_source == "ac", "battery_percent": 60, "status": "discharging"},
        "app": {"app_id": app_id, "app_name": "Test Game" if app_id else None, "running": running},
        "display": {"mode": display_mode, "note": None},
    }


class TelemetryTests(unittest.TestCase):
    def test_parse_jsonl_sample(self):
        sample = parse_jsonl_sample('{"schema":"fps.sample/1","frametime_ms":16.67,"fps":60,"source":"test"}')
        self.assertIsNotNone(sample)
        self.assertAlmostEqual(sample.frametime_ms, 16.67)
        self.assertAlmostEqual(sample.fps, 60)

    def test_parse_jsonl_rejects_bad_values(self):
        self.assertIsNone(parse_jsonl_sample("not json"))
        self.assertIsNone(parse_jsonl_sample('{"frametime_ms":0}'))
        self.assertIsNone(parse_jsonl_sample('{"frametime_ms":NaN}'))

    def test_parse_mangohud_csv_by_header(self):
        header = "fps,frametime,gpu_load"
        self.assertEqual(mangohud_columns(header), ["fps", "frametime", "gpu_load"])
        sample = parse_mangohud_csv_sample("58.8,17.0,91", mangohud_columns(header))
        self.assertIsNotNone(sample)
        self.assertEqual(sample.source, "mangohud")
        self.assertAlmostEqual(sample.frametime_ms, 17.0)

    def test_reader_handles_partial_lines(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as handle:
            path = handle.name
        reader = TelemetryFileReader(path, "jsonl", 5)
        reader.read_new()
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('{"frametime_ms":16.6}\n{"frametime_m')
            self.assertEqual(len(reader.read_new()), 1)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('s":16.7}\n')
            self.assertEqual(len(reader.read_new()), 1)
        finally:
            reader.close()
            os.unlink(path)

    def test_provider_self_test(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as handle:
            path = handle.name
        provider = TelemetryProvider({
            "telemetry_enabled": True,
            "telemetry_path": path,
            "telemetry_format": "jsonl",
            "telemetry_stale_seconds": 5,
        })
        provider.probe()
        if provider._reader:
            provider._reader.read_new()
        try:
            with open(path, "a", encoding="utf-8") as handle:
                for _ in range(40):
                    handle.write('{"frametime_ms":16.6}\n')
            result = asyncio.run(provider.test_source(60, 0.5))
            self.assertTrue(result["ok"])
            self.assertTrue(result["window"]["valid"])
            self.assertGreaterEqual(result["window"]["sample_count"], 30)
        finally:
            if provider._reader:
                provider._reader.close()
            os.unlink(path)

    def test_reader_parses_mangohud_csv(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as handle:
            handle.write("fps,frametime,gpu_load\n")
            handle.flush()
            path = handle.name
        reader = TelemetryFileReader(path, "auto", 5)
        reader.read_new()
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write("58.8,17.0,91\n")
            samples = reader.read_new()
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0].source, "mangohud")
            self.assertAlmostEqual(samples[0].frametime_ms, 17.0)
        finally:
            reader.close()
            os.unlink(path)

    def test_reader_marks_stale_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as handle:
            path = handle.name
        old = Path(path).stat().st_mtime - 60
        os.utime(path, (old, old))
        reader = TelemetryFileReader(path, "jsonl", 5)
        try:
            self.assertEqual(reader.read_new(), [])
            self.assertIn("stale", reader.stale_reason or "")
        finally:
            reader.close()
            os.unlink(path)

    def test_reader_resets_after_rotation(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as handle:
            path = handle.name
        reader = TelemetryFileReader(path, "jsonl", 5)
        try:
            reader.read_new()
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('{"frametime_ms":16.6}\n')
            self.assertEqual(len(reader.read_new()), 1)

            rotated = path + ".new"
            with open(rotated, "w", encoding="utf-8") as handle:
                handle.write('{"frametime_ms":17.0}\n')
            os.replace(rotated, path)
            reader.read_new()
            with open(path, "a", encoding="utf-8") as handle:
                handle.write('{"frametime_ms":16.8}\n')
            samples = reader.read_new()
            self.assertEqual(len(samples), 1)
            self.assertAlmostEqual(samples[0].frametime_ms, 16.8)
        finally:
            reader.close()
            os.unlink(path)

    def test_discovery_rejects_unrelated_files(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory) / "good.jsonl"
            bad = Path(directory) / "bad.jsonl"
            good.write_text('{"frametime_ms":16.6}\n', encoding="utf-8")
            bad.write_text("not telemetry\n", encoding="utf-8")
            self.assertEqual(discover_telemetry_file(directory, "auto", 60), str(good))

    def _sample_while_appending(self, provider, path, rows=50, target_fps=60):
        async def scenario():
            async def writer():
                with path.open("a", encoding="utf-8") as handle:
                    for _ in range(rows):
                        handle.write("58.8,17.0\n")
                        handle.flush()
                        await asyncio.sleep(0.01)

            window, _ = await asyncio.gather(
                provider.sample_window(
                    target_fps,
                    settle_seconds=0,
                    sample_seconds=0.8,
                    cancel_check=lambda: False,
                ),
                writer(),
            )
            return window

        return asyncio.run(scenario())

    def test_provider_rediscovers_new_session_file(self):
        with tempfile.TemporaryDirectory() as directory:
            old_path = Path(directory) / "session_old.jsonl"
            old_path.write_text('{"frametime_ms":16.6}\n', encoding="utf-8")
            old_ts = time.time() - 120
            os.utime(old_path, (old_ts, old_ts))

            provider = TelemetryProvider({
                "telemetry_enabled": True,
                "telemetry_path": directory,
                "telemetry_format": "auto",
                "telemetry_stale_seconds": 1,
            })
            provider.probe()
            self.assertIsNotNone(provider._reader)
            self.assertEqual(str(provider._reader.path), str(old_path))

            new_path = Path(directory) / "session_new.csv"
            new_path.write_text("fps,frametime\n", encoding="utf-8")
            window = self._sample_while_appending(provider, new_path)
            try:
                self.assertTrue(window.valid)
                self.assertGreaterEqual(window.sample_count, 30)
                self.assertEqual(window.source, "mangohud")
                self.assertIsNotNone(provider._reader)
                self.assertEqual(str(provider._reader.path), str(new_path))
                self.assertEqual(provider.state.path, str(new_path))
                self.assertEqual(provider.status()["path"], str(new_path))
            finally:
                if provider._reader:
                    provider._reader.close()

    def test_provider_recovers_from_limited_when_file_appears(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = TelemetryProvider({
                "telemetry_enabled": True,
                "telemetry_path": directory,
                "telemetry_format": "mangohud_csv",
                "telemetry_stale_seconds": 1,
            })
            provider.probe()
            self.assertFalse(provider.state.available)
            self.assertIsNone(provider._reader)

            new_path = Path(directory) / "session.csv"
            new_path.write_text("fps,frametime\n", encoding="utf-8")
            window = self._sample_while_appending(provider, new_path)
            try:
                self.assertTrue(window.valid)
                self.assertIsNotNone(provider._reader)
                self.assertEqual(str(provider._reader.path), str(new_path))
                self.assertTrue(provider.state.available)
                self.assertEqual(provider.state.mode, "frametime")
            finally:
                if provider._reader:
                    provider._reader.close()

    def test_analyze_frametimes(self):
        samples = [16.6] * 40
        window = analyze_frametimes_ms(samples, 60)
        self.assertTrue(window.valid)
        self.assertTrue(window.target_met)
        self.assertAlmostEqual(window.avg_fps, 1000 / 16.6, places=1)


class TunerSearchTests(unittest.TestCase):
    def test_binary_search_finds_lowest_passing_tdp(self):
        class FakeTelemetry:
            state = type("S", (), {"available": True, "mode": "frametime"})()
            def status(self):
                return {}
            async def sample_window(self, *args, **kwargs):
                from deckpilot.telemetry import TelemetryWindow
                tdp = fake_power.last_applied
                ok = tdp >= 8.0
                return TelemetryWindow(True, "ok", 40, target_fps=40, target_met=ok, stable_headroom=ok)

        class FakePower:
            last_applied = 15.0
            def apply_tdp(self, tdp_w, floor_w=4, ceiling_w=15):
                self.last_applied = tdp_w
                fake_power.last_applied = tdp_w
                return PowerApplyResult(True, tdp_w, "fake", "ok")

        from deckpilot.tuning import Tuner
        fake_power = FakePower()
        tuner = Tuner(fake_power, FakeTelemetry())
        result = asyncio.run(tuner._bounded_search(
            key="k",
            target_fps=40,
            floor_w=4,
            ceiling_w=15,
            profile={"settle_s": 0, "sample_s": 0, "step_down_w": 1, "step_up_w": 1},
            cancel_check=lambda: False,
            emit_progress=lambda payload: None,
        ))
        self.assertTrue(result.ok)
        self.assertGreaterEqual(result.applied_tdp_w, 8.0)
        self.assertLess(result.applied_tdp_w, 9.0)

    def test_warm_start_awaits_bounded_search_in_auto_mode(self):
        class FakeTelemetry:
            state = type("S", (), {"available": True, "mode": "frametime"})()

            def status(self):
                return {}

            def refresh_if_stale(self):
                return False

            async def sample_window(self, *args, **kwargs):
                from deckpilot.telemetry import TelemetryWindow

                tdp = fake_power.last_applied
                ok = tdp >= 8.0
                return TelemetryWindow(True, "ok", 40, target_fps=40, target_met=ok, stable_headroom=ok)

        class FakePower:
            last_applied = 15.0

            def apply_tdp(self, tdp_w, floor_w=4, ceiling_w=15):
                self.last_applied = tdp_w
                fake_power.last_applied = tdp_w
                return PowerApplyResult(True, tdp_w, "fake", "ok")

        from deckpilot.tuning import Tuner

        fake_power = FakePower()
        tuner = Tuner(fake_power, FakeTelemetry())
        result = asyncio.run(tuner.warm_start_or_tune(
            app_id="123",
            power_source="battery",
            display_mode="handheld",
            target_fps=40,
            settings={"floor_tdp_w": 4.0, "battery_ceiling_tdp_w": 15.0, "aggressiveness": "balanced"},
            cached_profile=None,
            cancel_check=lambda: False,
            emit_progress=lambda payload: None,
        ))
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "verified")
        self.assertGreaterEqual(result.applied_tdp_w, 8.0)
        self.assertLess(result.applied_tdp_w, 9.0)


class SettingsTests(unittest.TestCase):
    def test_migration_clamps_and_coerces(self):
        import json as _json
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(_json.dumps({
                "floor_tdp_w": "6",
                "ac_ceiling_tdp_w": 5,
                "battery_ceiling_tdp_w": 4,
                "target_fps": "40",
                "profiles": "bad",
            }), encoding="utf-8")
            store = SettingsStore(directory)
            config = store.get_tuning_config()
            self.assertEqual(store.get().get("schema_version"), 2)
            self.assertEqual(config["floor_tdp_w"], 6.0)
            self.assertGreaterEqual(config["ac_ceiling_tdp_w"], 6.0)
            self.assertGreaterEqual(config["battery_ceiling_tdp_w"], 6.0)
            self.assertEqual(config["target_fps"], 40)
            self.assertEqual(store.get().get("profiles"), {})

    def test_profile_lifecycle(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(directory)
            store.set_profile("k", {"tdp_w": 10, "updated_at": 1})
            self.assertIsNotNone(store.get_profile("k"))
            self.assertEqual(store.rename_profile("k", "Renamed")["app_name"], "Renamed")
            self.assertTrue(store.delete_profile("k"))
            self.assertIsNone(store.get_profile("k"))

    def test_profile_cap(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(directory)
            for index in range(120):
                store.set_profile(f"k{index}", {"tdp_w": 10, "updated_at": index})
            self.assertLessEqual(len(store.list_profiles()), 100)


class PowerControllerTests(unittest.TestCase):
    def test_deck_hardware_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            dmi = Path(directory)
            (dmi / "board_vendor").write_text("Valve", encoding="utf-8")
            (dmi / "sys_vendor").write_text("Valve", encoding="utf-8")
            (dmi / "product_name").write_text("Jupiter", encoding="utf-8")
            self.assertTrue(power_mod.is_deck_hardware(dmi))
            (dmi / "product_name").write_text("Galileo", encoding="utf-8")
            self.assertTrue(power_mod.is_deck_hardware(dmi))
            (dmi / "board_vendor").write_text("ASUSTeK COMPUTER INC.", encoding="utf-8")
            (dmi / "sys_vendor").write_text("ASUSTeK COMPUTER INC.", encoding="utf-8")
            (dmi / "product_name").write_text("ROG Ally RC71L", encoding="utf-8")
            self.assertFalse(power_mod.is_deck_hardware(dmi))
        self.assertFalse(power_mod.is_deck_hardware(Path("/nonexistent-dmi-root")))

    def test_discover_cap_paths_single_card_prefers_power1(self):
        with tempfile.TemporaryDirectory() as directory:
            drm = Path(directory)
            card0_hwmon = drm / "card0" / "device" / "hwmon" / "hwmon0"
            card0_hwmon.mkdir(parents=True)
            (card0_hwmon / "power1_cap").write_text("15000000", encoding="utf-8")
            (card0_hwmon / "power2_cap").write_text("15000000", encoding="utf-8")
            card1_hwmon = drm / "card1" / "device" / "hwmon" / "hwmon1"
            card1_hwmon.mkdir(parents=True)
            (card1_hwmon / "power1_cap").write_text("15000000", encoding="utf-8")
            (drm / "card0-eDP-1").mkdir()
            self.assertEqual(power_mod._discover_cap_paths(drm), [card0_hwmon / "power1_cap"])
        with tempfile.TemporaryDirectory() as directory:
            drm = Path(directory)
            hwmon = drm / "card0" / "device" / "hwmon" / "hwmon0"
            hwmon.mkdir(parents=True)
            (hwmon / "power2_cap").write_text("15000000", encoding="utf-8")
            self.assertEqual(power_mod._discover_cap_paths(drm), [hwmon / "power2_cap"])

    def test_power_controller_clamps_to_node_limits_and_restores(self):
        with tempfile.TemporaryDirectory() as directory:
            device = Path(directory) / "card0" / "device"
            hwmon = device / "hwmon" / "hwmon0"
            hwmon.mkdir(parents=True)
            cap = hwmon / "power1_cap"
            cap.write_text("20000000", encoding="utf-8")
            (hwmon / "power1_cap_min").write_text("5000000", encoding="utf-8")
            (hwmon / "power1_cap_max").write_text("28000000", encoding="utf-8")
            gpu_level = device / "power_dpm_force_performance_level"
            gpu_level.write_text("auto", encoding="utf-8")

            original_deck = power_mod.is_deck_hardware
            original_discover = power_mod._discover_cap_paths
            original_cache = power_mod._POWER_CAP_CACHE
            power_mod.is_deck_hardware = lambda dmi_root=None: True
            power_mod._discover_cap_paths = lambda drm_root=None: [cap]
            power_mod._POWER_CAP_CACHE = None
            try:
                controller = power_mod.PowerController()

                result = controller.apply_tdp(15.0, floor_w=4.0, ceiling_w=30.0)
                self.assertTrue(result.ok)
                self.assertAlmostEqual(result.applied_tdp_w, 15.0)
                self.assertEqual(cap.read_text(encoding="utf-8").strip(), "15000000")

                low = controller.apply_tdp(3.0, floor_w=3.0, ceiling_w=30.0)
                self.assertTrue(low.ok)
                self.assertAlmostEqual(low.applied_tdp_w, 5.0)
                self.assertEqual(cap.read_text(encoding="utf-8").strip(), "5000000")

                high = controller.apply_tdp(30.0, floor_w=3.0, ceiling_w=30.0)
                self.assertTrue(high.ok)
                self.assertAlmostEqual(high.applied_tdp_w, 28.0)
                self.assertEqual(cap.read_text(encoding="utf-8").strip(), "28000000")

                restore = controller.restore_defaults()
                self.assertTrue(restore.ok)
                self.assertEqual(cap.read_text(encoding="utf-8").strip(), "20000000")
                self.assertEqual(gpu_level.read_text(encoding="utf-8").strip(), "auto")
            finally:
                power_mod.is_deck_hardware = original_deck
                power_mod._discover_cap_paths = original_discover
                power_mod._POWER_CAP_CACHE = original_cache

    def test_power_controller_refuses_non_deck(self):
        original_deck = power_mod.is_deck_hardware
        original_cache = power_mod._POWER_CAP_CACHE
        power_mod.is_deck_hardware = lambda dmi_root=None: False
        power_mod._POWER_CAP_CACHE = None
        try:
            controller = power_mod.PowerController()
            result = controller.apply_tdp(15.0, floor_w=4.0, ceiling_w=30.0)
            self.assertFalse(result.ok)
            self.assertEqual(result.method, "unsupported_hardware")
            capabilities = controller.capabilities()
            self.assertFalse(capabilities["is_deck_hardware"])
            self.assertFalse(capabilities["can_write_sysfs_caps"])
        finally:
            power_mod.is_deck_hardware = original_deck
            power_mod._POWER_CAP_CACHE = original_cache


class OrchestratorTests(unittest.TestCase):
    def test_ac_battery_defaults_and_idle_restore(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                settings = SettingsStore(directory)
                orchestrator = Orchestrator(settings, noop_emit)
                fake_power = FakePower()
                orchestrator.power = fake_power
                orchestrator.tuner.power = fake_power
                original = orch.build_context_snapshot

                try:
                    orch.build_context_snapshot = lambda app=None: context("123", True, "battery", "handheld")
                    await orchestrator.set_manual_mode(True)
                    self.assertEqual(orchestrator.state.applied_tdp_w, 10.0)

                    orch.build_context_snapshot = lambda app=None: context(None, False, "battery", "handheld")
                    await orchestrator._tick()
                    self.assertEqual(orchestrator.state.phase, "restored_idle")
                    self.assertGreaterEqual(fake_power.restores, 1)

                    settings.update({"restore_on_game_exit": False})
                    orchestrator._restored_for_idle = False
                    orchestrator.state.phase = "manual"
                    before = len(fake_power.applied)
                    await orchestrator._tick()
                    self.assertEqual(orchestrator.state.phase, "idle_no_game")
                    self.assertEqual(len(fake_power.applied), before)

                    orch.build_context_snapshot = lambda app=None: context("123", True, "ac", "external")
                    await orchestrator.set_manual_mode(False)
                    await orchestrator.set_manual_mode(True)
                    self.assertEqual(orchestrator.state.applied_tdp_w, 15.0)

                    await orchestrator.stop()
                finally:
                    orch.build_context_snapshot = original

        asyncio.run(run())

    def test_manual_pin_waits_for_running_game(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                settings = SettingsStore(directory)
                orchestrator = Orchestrator(settings, noop_emit)
                fake_power = FakePower()
                orchestrator.power = fake_power
                orchestrator.tuner.power = fake_power
                original = orch.build_context_snapshot
                orch.build_context_snapshot = lambda app=None: context(
                    app.app_id if app else None,
                    bool(app.running) if app else False,
                    "battery",
                    "handheld",
                )
                try:
                    await orchestrator.set_manual_mode(True)
                    self.assertTrue(orchestrator.state.manual_enabled)
                    self.assertEqual(fake_power.applied, [])
                    self.assertEqual(settings.list_profiles(), [])

                    await orchestrator.set_manual_tdp(18.0)
                    self.assertEqual(fake_power.applied, [])
                    self.assertEqual(settings.list_profiles(), [])

                    await orchestrator.update_app_context("123", "Test Game", True)
                    for _ in range(50):
                        if orchestrator.state.applied_tdp_w is not None:
                            break
                        await asyncio.sleep(0.01)

                    self.assertIn(10.0, fake_power.applied)
                    profiles = settings.list_profiles()
                    self.assertEqual(len(profiles), 1)
                    self.assertEqual(profiles[0]["app_id"], "123")
                    self.assertFalse(any("unknown" in p.get("key", "") for p in profiles))
                    await orchestrator.stop()
                finally:
                    orch.build_context_snapshot = original

        asyncio.run(run())


class RenderTests(unittest.TestCase):
    def test_recommendation(self):
        docked = recommend_render_preset(context("123", True, "battery", "external"))
        self.assertEqual(docked["id"], "docked_720p_upscale")
        handheld = recommend_render_preset(context("123", True, "ac", "handheld"))
        self.assertEqual(handheld["id"], "handheld_native")


if __name__ == "__main__":
    unittest.main()
