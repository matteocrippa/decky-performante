<p align="center">
  <img src="assets/banner.png" alt="DeckPilot" width="760">
</p>

<p align="center">
  <a href="https://github.com/matteocrippa/decky-performante/actions/workflows/ci.yml"><img src="https://github.com/matteocrippa/decky-performante/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <img src="https://img.shields.io/badge/license-BSD--3--Clause-blue.svg" alt="BSD-3-Clause">
  <img src="https://img.shields.io/badge/Decky-Loader-1f6feb.svg" alt="Decky Loader">
  <img src="https://img.shields.io/badge/SteamOS-3.x-1f6feb.svg" alt="SteamOS 3.x">
</p>

<p align="center">
  Automatic power &amp; performance orchestration for Steam Deck — applies the lowest sustainable TDP per game and power state.
</p>

## Preview

<p align="center">
  <img src="assets/qam-preview.png" alt="DeckPilot Quick Access Menu panel" width="420">
</p>

<p align="center">
  <sub>Illustrative layout preview of the Decky Quick Access Menu panel; final styling follows the active Decky/SteamOS theme.</sub>
</p>

## What it does

- Detects the running game in the background using Steam app lifetime notifications, with `Router.MainRunningApp` polling as fallback.
- Detects AC/battery power source and handheld/external display state from sysfs.
- Pins TDP per game + power state + display mode + target FPS bucket.
- Applies separate AC and battery default TDPs when no per-game profile exists.
- Saves, renames, deletes, and reapplies profiles from the QAM panel.
- Restores original sysfs power caps and GPU performance level on game exit, disable, or unload (configurable).
- Consumes MangoHud CSV or JSONL frametime telemetry with staleness and partial-line handling, and re-discovers new log files across game sessions.
- Gates power writes to Steam Deck hardware and clamps requests to the hwmon node's own min/max limits.
- Exposes diagnostics (recent decisions, reverts, telemetry status) for bug reports.
- Recommends docked/handheld render + upscaling presets without modifying game settings automatically.

## Installation

DeckPilot requires Decky Loader on SteamOS 3.x and runs as a root plugin.

1. Install DeckPilot from the Decky plugin store, or
2. Download `out/deckpilot.zip` from a [GitHub release](https://github.com/matteocrippa/decky-performante/releases) (or build it with `pnpm run package`) and install it from Decky Loader.

## User controls

### Main

- **Pin TDP for this game**: manual mode; always wins over automatic tuning. Requires a running game.
- **Manual TDP**: 4–25 W, debounced and saved per context.
- **Automatic tuning**: bounded search using frametime telemetry. If telemetry is disabled/stale, DeckPilot applies the power-state default without fine search.
- **Target FPS**, **Tune / Re-evaluate now**, **Reset current profile**.

### Telemetry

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

### Safety & defaults

- Restore on game exit.
- Pause below a configurable battery percentage.
- Tuning aggressiveness: gentle / balanced / aggressive.
- TDP floor, AC ceiling, battery ceiling.
- AC default TDP and battery default TDP.

### Render presets

- Recommend-only presets for handheld native, docked 720p upscale, docked 1080p upscale/integer scaling, and docked 1080p native.
- DeckPilot never edits launch options or in-game settings automatically; recommended launch-option hints are shown for manual application.

### Diagnostics

- Recent events with timestamps, apply/revert reasons, telemetry status, and profile actions.
- Copy the diagnostics text when reporting issues.

## Safety behavior

- Power writes are gated to Steam Deck-class hardware (Valve/Jupiter/Galileo DMI) and clamped to each hwmon node's `power*_cap_min`/`power*_cap_max`.
- Manual mode is paused and defaults restored when no game is running.
- Tuning pauses below the configurable battery threshold.
- Saved profiles can only be applied to the game they belong to.
- TDP floor and AC/battery ceilings are validated together before saving.
- Destructive profile deletion and high-TDP manual overrides (above the default 15 W cap) require confirmation.

## Requirements and permissions

- SteamOS 3.x with Decky Loader.
- Root plugin flag is required because DeckPilot writes amdgpu sysfs power caps for TDP control.
- On non-Deck systems or without root/sysfs access, the plugin reports unavailable capabilities and refuses power writes. When writes are allowed, requests are bounded and original values are restored when possible.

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
- `assets/` — README banner and QAM preview images
- `PRD.md` — product requirements and phased roadmap

## Current limitations

- Telemetry must be produced externally (MangoHud CSV or a JSONL producer); DeckPilot does not inject an FPS counter into games.
- Render presets are recommendations only.
- On-device validation is still required for sysfs cap paths, game detection across Steam updates, and restore behavior.

## License

BSD-3-Clause. See [`LICENSE`](LICENSE).
