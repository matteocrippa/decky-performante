# PRD: DeckPilot — Automatic Power & Performance Orchestration (Steam Deck)

## Overview
- **Working title:** DeckPilot (provisional)
- **Platform:** Decky Loader plugin, SteamOS 3.x (handheld + docked/desktop)
- **Status:** Draft
- **Summary:** Single orchestration layer that auto-balances performance vs. battery per game and power state — applying the lowest sustainable TDP to hold a target FPS — plus phased render/upscaling guidance.

## Problem
- **Battery:** Default TDP/frame caps are manual or conservative → unrealized gains.
- **Transitions:** Dock/AC vs. battery profiles are manual/incomplete.
- **Tension:** Pareto-optimal point per game needs frametime measurement + iterative search (impractical by hand).
- **Docked:** ~15W APU can't drive native 4K; render-low + upscale is the path, not coordinated with power tuning today.

## Existing building blocks
| Component | Capability |
|---|---|
| **DeckyTDPTuner** | Auto “find lowest TDP” (binary/stepped from 15W), settle 5s / sample 10s, jitter-aware step-up, per-game persist, live adjust, AC full-power + GPU pin. Go → amdgpu sysfs. |
| **PowerDeck** | Per-game × per-power-source TDP/CPU/GPU profiles, auto-apply, ryzenadj. |
| **PowerTools** | Manual TDP/CPU/GPU + per-game profiles. |

**Gap:** primitives exist, but no unified orchestrator; render/upscale not coordinated safely.

## Goals
1. Auto-tune power per game → lowest sustainable TDP holding target FPS with acceptable stability.
2. Auto-switch AC/docked (perf-biased) vs. battery (efficiency-biased).
3. Persist per-game profiles (game × context × target FPS).
4. Live adjust w/ hysteresis + revert; user overrides win.
5. Phased render/upscale guidance; automate only validated, low-risk knobs later.

## Non-Goals
- Hardware damage prevention beyond guardrails. Manual control replaces auto (explicit override precedence). No broad auto-mutation of Gamescope/in-game settings in MVP (fragile/deferred). No hardware beyond Deck-class initially.

## Solution — Orchestration flow
1. **Detect context:** power source, dock/display bucket, running game, display-mode bucket, telemetry validity.
2. **Select policy:**
   - Battery + game → cached profile or run bounded auto-tune.
   - AC/docked/desktop → saved AC profile or perf-biased defaults (within user ceiling).
   - No game / exit / unload → restore.
3. **Tune & apply (when needed):** bounded search → apply → persist on verified success.
4. **Monitor & adapt:** valid windows only; live adjust w/ hysteresis; revert to last-known-good on failure/invalid telemetry/user cancel.

### Signals & defaults
- **Telemetry:** frametime/FPS source preferred; fallback → no fine search, cached/conservative default, “limited telemetry” UI state.
- **Validity:** settle 5s → sample 10s (min); exclude menus/loading via heuristics; require K valid windows (default 2) before commit.
- **Target met:** avg frametime ≤ budget AND 5% low ≤ budget×1.05. Sustained miss: 2 consecutive valid windows. Jitter: step up only if smoother ≥25%.

## Smarter algorithm (perf vs. battery)
- **Objective:** minimize avg power s.t. target/5%-low/smoothness.
- **Inputs:** target FPS, power state, cached profile, bounds/overrides.
- **Bounds:** floor default 4W (configurable), ceiling context-safe (AC within user ceiling).
- **Warm start:** cached → verify → re-search on miss/user/context change.
- **Search:** coarse-to-fine downward while target met; settle 5s → sample 10s. Stop on stable pass near min, timeout (≤90s / ≤8 steps), or no pass → revert.
- **Jitter gate:** step up (+1W) until smoother by ≥25% or bound.
- **Live:** +2W sustained miss, +4W severe; −1W after stable headroom; hysteresis (raise faster); revert on repeated failure.
- **Guards:** treat throttling indicators as constraints; avoid cliffs; battery biases efficiency + stricter stability; AC biases headroom.

## Lower-resolution & upscaling strategy
- **Rationale:** ~15W APU can't native-4K; render-low + upscale is the path.
- **Hierarchy:** display/output ↔ Gamescope/virtual container ↔ in-game. Per (game, display mode, power state).
- **Indicative costs:** integer (~0%) < FSR1/TAAU-TSR (low) < in-game FSR2 (moderate).
- **Presets:** Docked 4K → ~720p render + upscale to 4K (30/40 FPS, capped AC); Docked 4K lighter → ~1080p + upscale; Docked 1080/1440 → 720p–1080p + FSR; Handheld → native/panel or slight reduction + low-overhead upscale.
- **Complementary (advisory/opt-in):** frame caps (30/40), VRR/tearing, smoothness aids, ProtonGE/DXVK_ASYNC/FSR injection, VRAM/asset tweaks, CPU/GPU balance.
- **Phasing:** v0.3 recommend-only; v0.4+ opt-in per-title allowlist automation; experimental closed-loop render↔TDP later.

## Safety & guardrails
- Bounds (default floor 4W, context ceilings); revert to last-known-good/safe default on miss/jitter/instability.
- Restore on game exit / unload. User overrides take precedence and pause auto-tuning.
- Log context, telemetry status, decisions, applied caps, revert reasons.

## Roadmap
- **v0.1 MVP:** telemetry spike + context, bounded auto-TDP, persistence, QAM UI/status; no render automation.
- **v0.2:** live adaptation (valid windows, hysteresis, throttle-aware, revert).
- **v0.3:** render-aware recommendations (display detection, presets).
- **v0.4+:** opt-in safe render-knob automation, battery/perf estimates.
- **Experimental:** closed-loop render↔TDP.

## Success metrics
- **Efficiency:** battery drain/playtime vs. baseline at comparable target FPS/context.
- **Performance:** % valid time meeting target + 5% low.
- **Stability:** jitter/revert rate, convergence time.
- **Trust:** low override rate after convergence.

## Open questions
- Telemetry source reliability across native/Proton.
- Throttle signals available.
- Safe automation surface for render/launch knobs.
- Docked display-mode bucketing.
- Default target FPS/aggressiveness.
