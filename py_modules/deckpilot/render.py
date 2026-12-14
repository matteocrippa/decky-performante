from __future__ import annotations

from typing import Any

RENDER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "auto",
        "label": "Auto (recommended)",
        "render_resolution": "context-dependent",
        "upscaler": "context-dependent",
        "target_fps": "30/40 battery, 40/60 AC",
        "notes": "DeckPilot recommends a preset based on display mode and power state.",
        "launch_options_hint": "",
    },
    {
        "id": "handheld_native",
        "label": "Handheld native",
        "render_resolution": "800p / native panel",
        "upscaler": "none or FSR quality if needed",
        "target_fps": "40",
        "notes": "Best clarity on the built-in panel; lowest overhead.",
        "launch_options_hint": "Set in-game resolution to 800p and enable FSR Quality only if needed.",
    },
    {
        "id": "docked_720p_upscale",
        "label": "Docked 4K: 720p + upscale",
        "render_resolution": "720p internal",
        "upscaler": "FSR/TAAU to 4K output",
        "target_fps": "30/40",
        "notes": "Highest battery savings for docked 4K TVs.",
        "launch_options_hint": "Use gamescope -w 1280 -h 720 -W 3840 -H 2160 -- %command% then enable FSR.",
    },
    {
        "id": "docked_1080p_upscale",
        "label": "Docked 4K: 1080p + upscale",
        "render_resolution": "1080p internal",
        "upscaler": "FSR quality",
        "target_fps": "40/60",
        "notes": "Balanced clarity and performance for docked 4K.",
        "launch_options_hint": "Use gamescope -w 1920 -h 1080 -W 3840 -H 2160 -- %command% then enable FSR.",
    },
    {
        "id": "docked_1080p_integer",
        "label": "Docked 4K: 1080p integer",
        "render_resolution": "1080p internal",
        "upscaler": "integer scaling",
        "target_fps": "40/60",
        "notes": "Best for retro/pixel-art titles; near-zero upscaler cost.",
        "launch_options_hint": "Use gamescope -w 1920 -h 1080 -W 3840 -H 2160 --integer-scaling -- %command%.",
    },
    {
        "id": "docked_1080p_native",
        "label": "Docked 1080p native",
        "render_resolution": "1080p output",
        "upscaler": "none",
        "target_fps": "40/60",
        "notes": "For lighter titles on 1080p displays.",
        "launch_options_hint": "Set in-game resolution to 1080p; cap FPS to 40/60.",
    },
]


def get_render_presets() -> list[dict[str, Any]]:
    return [dict(preset) for preset in RENDER_PRESETS]


def recommend_render_preset(ctx: dict[str, Any]) -> dict[str, Any]:
    display = (ctx.get("display") or {}).get("mode", "unknown")
    power = (ctx.get("power") or {}).get("source", "unknown")

    if display == "external":
        preset_id = "docked_1080p_upscale" if power == "ac" else "docked_720p_upscale"
    elif display == "handheld":
        preset_id = "handheld_native"
    else:
        preset_id = "auto"

    preset = next((p for p in RENDER_PRESETS if p["id"] == preset_id), RENDER_PRESETS[0])
    result = dict(preset)
    result["reason"] = f"Recommended for display={display}, power={power}"
    return result
