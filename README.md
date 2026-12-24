# DeckPilot (decky-performante)

DeckPilot is a Decky Loader plugin for Steam Deck that manages TDP per game and power state. Manual per-game profiles work immediately; automatic tuning is available when a validated FPS/frametime telemetry file is enabled.

## What it does

- Detects the running game in the background using Steam app lifetime notifications, with `Router.MainRunningApp` polling as fallback.
- Detects AC/battery power source and handheld/external display state from sysfs.
- Pins TDP per game + power state + display mode + target FPS bucket.
- Applies separate AC and battery default TDPs when no per-game profile exists.
- Saves, renames, deletes, and reapplies profiles from the QAM panel.
- Restores original sysfs power caps and GPU performance level on game exit, disable, or unload (configurable).
- Consumes MangoHud CSV or JSONL frametime telemetry with staleness and partial-line handling.
- Exposes diagnostics (recent decisions, reverts, telemetry status) for bug reports.
- Recommends docked/handheld render + upscaling presets without modifying game settings automatically.

## User controls

**Main**
- **Pin TDP for this game**: manual mode; always wins over automatic tuning.
- **Manual TDP**: 4–25 W, debounced and saved per context.
- **Automatic tuning**: bounded search using frametime telemetry. If telemetry is disabled/stale, DeckPilot applies the power-state default without fine search.
- **Target FPS**, **Tune / Re-evaluate now**, **Reset current profile**.

**Telemetry**
- Enable telemetry, choose `auto` / `jsonl` / `mangohud_csv`, set a file or folder path, and configure the stale timeout.
- JSONL schema (one complete line per sample):
  ```json
  {"schema":"fps.sample/1","ts_ns":1770000000123456789,"mono_ns":812345678901,"seq":1042,"source":"mangohud","fps":58.7,"frametime_ms":17.03}
  ```
  `frametime_ms` or `fps` is required; `mono_ns` is optional but recommended for freshness checks.
- MangoHud CSV is auto-detected by its `fps,frametime,...` header. Example launch setup:
  ```text
  MANGOHUD_CONFIG=read_cfg,autostart_log=5,log_interval=100,output_folder=/home/deck/mangologs mangohud %command%
  ```
  Point DeckPilot at `/home/deck/mangologs` or leave the path empty for auto discovery.
- Use **Test telemetry for 3 seconds** in QAM to verify the source before enabling automatic tuning; the result is also written to diagnostics.

**Safety & defaults**
- Restore on game exit.
- Tuning aggressiveness: gentle / balanced / aggressive.
- TDP floor, AC ceiling, battery ceiling.
- AC default TDP and battery default TDP.

**Render presets**
- Recommend-only presets for handheld native, docked 720p upscale, docked 1080p upscale/integer scaling, and docked 1080p native.
- DeckPilot never edits launch options or in-game settings automatically; recommended launch-option hints are shown for manual application.

**Diagnostics**
- Recent events with timestamps, apply/revert reasons, telemetry status, and profile actions.
- Copy the diagnostics text when reporting issues.

## Safety behavior

- Manual mode is paused and defaults restored when no game is running.
- Tuning pauses below the configurable battery threshold.
- Saved profiles can only be applied to the game they belong to.
- TDP floor and AC/battery ceilings are validated together before saving.
- Destructive profile deletion and high-TDP manual apply require confirmation.

## Requirements and permissions

- SteamOS 3.x with Decky Loader.
- Root plugin flag is required because DeckPilot writes amdgpu sysfs power caps for TDP control.
- On non-Deck systems or without root/sysfs access, the plugin reports unavailable capabilities and avoids unsafe tuning. Power writes are bounded and original values are restored when possible.

## Development

```bash
pnpm install
pnpm test
pnpm run build
```

`pnpm test` runs Python unit tests and TypeScript typecheck. `pnpm run build` produces `dist/index.js`. `pnpm run package` builds a Decky-ready `out/deckpilot.zip` with `plugin.json` at the archive root (requires `zip`). Pushing a `v*` tag runs the release workflow and attaches that zip to a GitHub release.

Package/install the plugin folder with Decky Loader using the normal structure (`plugin.json`, `package.json`, `dist/`, `main.py`, `py_modules/`, `LICENSE`, `README.md`).

## Repository structure

- `src/index.tsx` — QAM UI
- `src/currentGame.ts` — background running-game detection and React hook
- `main.py` — Decky backend RPC surface and lifecycle
- `py_modules/deckpilot/` — orchestration, context detection, telemetry, power control, tuning, persistence, render presets
- `tests/test_deckpilot.py` — backend unit tests
- `PRD.md` — product requirements and phased roadmap

## Current limitations

- Telemetry must be produced externally (MangoHud CSV or a JSONL producer); DeckPilot does not inject an FPS counter into games.
- Render presets are recommendations only.
- On-device validation is still required for sysfs cap paths, game detection across Steam updates, and restore behavior.

## License

BSD-3-Clause. See [`LICENSE`](LICENSE).
