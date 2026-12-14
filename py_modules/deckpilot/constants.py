from __future__ import annotations

from dataclasses import dataclass

PLUGIN_VERSION = "0.1.0"

DEFAULT_TARGET_FPS = 40
DEFAULT_TDP_W = 15.0
DEFAULT_FLOOR_TDP_W = 4.0
DEFAULT_CEILING_TDP_W = 15.0
AC_CEILING_TDP_W = 15.0

SETTLE_SECONDS = 5.0
SAMPLE_SECONDS = 10.0
MIN_SAMPLE_COUNT = 30
VALID_WINDOWS_REQUIRED = 2
STABLE_HEADROOM_WINDOWS = 3
MAX_TUNE_SECONDS = 90.0
MAX_TUNE_STEPS = 8
LIVE_EVAL_INTERVAL_SECONDS = 12.0
MIN_APPLY_INTERVAL_SECONDS = 10.0

JITTER_IMPROVEMENT_THRESHOLD = 0.25
TARGET_MARGIN_RATIO = 0.95
FIVE_PERCENT_LOW_RATIO = 1.05

TDP_STEP_DOWN_W = 1.0
TDP_STEP_UP_SMALL_W = 1.0
TDP_STEP_UP_MEDIUM_W = 2.0
TDP_STEP_UP_LARGE_W = 4.0

AGGRESSIVENESS_PROFILES: dict[str, dict[str, float]] = {
    "gentle": {"step_down_w": 0.5, "step_up_w": 1.5, "settle_s": 7.0, "sample_s": 12.0},
    "balanced": {"step_down_w": 1.0, "step_up_w": 1.0, "settle_s": SETTLE_SECONDS, "sample_s": SAMPLE_SECONDS},
    "aggressive": {"step_down_w": 1.5, "step_up_w": 1.0, "settle_s": 3.0, "sample_s": 7.0},
}

MAX_DIAGNOSTICS = 100
SETTINGS_FILENAME = "settings.json"

POWER_SUPPLY_ROOT = "/sys/class/power_supply"
AMDGPU_HWMON_ROOT = "/sys/class/drm"
GPU_CLOCK_LEVEL_PATH = "/sys/class/drm/card0/device/power_dpm_force_performance_level"


@dataclass(frozen=True)
class TuneBounds:
    floor_w: float = DEFAULT_FLOOR_TDP_W
    ceiling_w: float = DEFAULT_CEILING_TDP_W
