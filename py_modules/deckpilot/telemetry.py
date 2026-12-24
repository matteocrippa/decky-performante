from __future__ import annotations

import asyncio
import csv
import glob
import json
import os
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional

from .constants import (
    FIVE_PERCENT_LOW_RATIO,
    JITTER_IMPROVEMENT_THRESHOLD,
    MIN_SAMPLE_COUNT,
    SAMPLE_SECONDS,
    SETTLE_SECONDS,
    STABLE_HEADROOM_WINDOWS,
    TARGET_MARGIN_RATIO,
)


@dataclass
class TelemetrySample:
    frametime_ms: float
    fps: Optional[float]
    mono_ns: int
    source: str


@dataclass
class TelemetryWindow:
    valid: bool
    reason: str
    sample_count: int
    avg_fps: Optional[float] = None
    avg_frametime_ms: Optional[float] = None
    five_percent_low_fps: Optional[float] = None
    jitter_score: Optional[float] = None
    target_fps: Optional[int] = None
    target_met: bool = False
    stable_headroom: bool = False
    sustained_miss: bool = False
    source: Optional[str] = None


@dataclass
class TelemetryState:
    available: bool = False
    mode: str = "disabled"
    detail: str = "Telemetry disabled"
    source: Optional[str] = None
    path: Optional[str] = None
    last_sample_age_ms: Optional[float] = None
    recent_windows: List[TelemetryWindow] = field(default_factory=list)

    def push_window(self, window: TelemetryWindow, max_keep: int = 10) -> None:
        self.recent_windows.append(window)
        if len(self.recent_windows) > max_keep:
            self.recent_windows = self.recent_windows[-max_keep:]


def _finite_float(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def _first_finite(mapping: dict, keys: tuple[str, ...]) -> Optional[float]:
    for key in keys:
        if key in mapping:
            value = _finite_float(mapping.get(key))
            if value is not None:
                return value
    return None


def parse_jsonl_sample(line: str) -> Optional[TelemetrySample]:
    try:
        obj = json.loads(
            line,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("non-finite number")),
        )
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None

    frametime = _first_finite(obj, ("frametime_ms", "frame_time_ms", "frametime", "ms"))
    fps = _first_finite(obj, ("fps", "avg_fps", "average_fps"))
    if frametime is None and fps is not None and fps > 0:
        frametime = 1000.0 / fps
    if frametime is None or frametime <= 0 or frametime > 1000:
        return None

    mono_ns = _first_finite(obj, ("mono_ns", "monotonic_ns"))
    now_ns = time.monotonic_ns()
    sample_mono_ns = int(mono_ns) if mono_ns is not None and mono_ns > 0 else now_ns

    return TelemetrySample(
        frametime_ms=frametime,
        fps=fps if fps is not None and fps > 0 else 1000.0 / frametime,
        mono_ns=sample_mono_ns,
        source=str(obj.get("source") or "jsonl"),
    )


def parse_mangohud_csv_sample(line: str, columns: List[str]) -> Optional[TelemetrySample]:
    try:
        row = next(csv.reader([line]))
    except (csv.Error, StopIteration):
        return None
    if len(row) != len(columns):
        return None
    data = dict(zip(columns, row))
    frametime = _first_finite(data, ("frametime", "frametime_ms", "frame_time_ms"))
    if frametime is None or frametime <= 0 or frametime > 1000:
        return None
    fps = _first_finite(data, ("fps",))
    return TelemetrySample(
        frametime_ms=frametime,
        fps=fps if fps is not None and fps > 0 else 1000.0 / frametime,
        mono_ns=time.monotonic_ns(),
        source="mangohud",
    )


def mangohud_columns(line: str) -> Optional[List[str]]:
    stripped = line.strip()
    if not stripped.lower().startswith("fps,frametime"):
        return None
    columns = [column.strip().lower() for column in stripped.split(",")]
    if "fps" not in columns or "frametime" not in columns:
        return None
    return columns


def _has_telemetry_shape(path: Path, fmt: str = "auto") -> bool:
    try:
        if path.stat().st_size == 0:
            return True
        with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
            for _ in range(100):
                line = handle.readline()
                if not line:
                    return False
                stripped = line.strip()
                if not stripped:
                    continue
                if fmt in ("auto", "jsonl") and parse_jsonl_sample(stripped) is not None:
                    return True
                if fmt in ("auto", "mangohud_csv") and mangohud_columns(stripped):
                    return True
            return False
    except OSError:
        return False


def _matching_telemetry_files(directory: Path, fmt: str = "auto") -> list[Path]:
    candidates: list[Path] = []
    if fmt in ("auto", "jsonl"):
        candidates.extend(directory.glob("*.jsonl"))
    if fmt in ("auto", "mangohud_csv"):
        candidates.extend(directory.glob("*.csv"))

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return -1.0

    candidates.sort(key=_mtime, reverse=True)
    return [
        candidate for candidate in candidates
        if not candidate.name.endswith("_summary.csv") and _has_telemetry_shape(candidate, fmt)
    ]


def discover_telemetry_file(preferred_path: str = "", fmt: str = "auto", stale_seconds: float = 5.0) -> Optional[str]:
    expanded = os.path.expanduser(preferred_path.strip()) if preferred_path else ""
    if expanded:
        path = Path(expanded)
        if path.is_file():
            return str(path) if _has_telemetry_shape(path, fmt) else None
        if path.is_dir():
            matches = _matching_telemetry_files(path, fmt)
            return str(matches[0]) if matches else None

    home = os.environ.get("DECKY_USER_HOME") or os.path.expanduser("~")
    directories = [Path(home), Path(home) / "mangologs"]
    now = time.time()
    fresh: list[Path] = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in _matching_telemetry_files(directory, fmt):
            try:
                if (now - path.stat().st_mtime) <= max(30.0, stale_seconds * 4):
                    fresh.append(path)
            except OSError:
                continue
    if not fresh:
        return None
    return str(max(fresh, key=lambda p: p.stat().st_mtime))


class TelemetryFileReader:
    def __init__(self, path: str, fmt: str = "auto", stale_seconds: float = 5.0):
        self.path = Path(path)
        self.fmt = fmt
        self.stale_seconds = max(1.0, float(stale_seconds))
        self._fh = None
        self._ident: Optional[tuple[int, int]] = None
        self._offset = 0
        self._partial = ""
        self._columns: Optional[List[str]] = None
        self._resolved_fmt: Optional[str] = None if fmt == "auto" else fmt
        self.last_sample_mono_ns: Optional[int] = None
        self.stale_reason: Optional[str] = None

    def close(self) -> None:
        if self._fh:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None

    def _reset(self, ident: tuple[int, int]) -> None:
        if self._fh:
            self.close()
        self._fh = self.path.open("r", encoding="utf-8", errors="replace", newline="")
        self._ident = ident
        self._partial = ""
        self._columns = None
        if self.fmt != "auto":
            self._resolved_fmt = self.fmt

        if self.fmt in ("auto", "mangohud_csv"):
            try:
                with self.path.open("r", encoding="utf-8", errors="replace", newline="") as probe:
                    for _ in range(100):
                        line = probe.readline()
                        if not line:
                            break
                        stripped = line.strip()
                        if not stripped:
                            continue
                        if self.fmt == "auto" and stripped.startswith("{"):
                            self._resolved_fmt = "jsonl"
                            break
                        columns = mangohud_columns(stripped)
                        if columns:
                            self._columns = columns
                            self._resolved_fmt = "mangohud_csv"
                            break
            except Exception:
                pass

        self._fh.seek(0, os.SEEK_END)
        self._offset = self._fh.tell()

    def read_new(self) -> List[TelemetrySample]:
        try:
            stat = self.path.stat()
        except OSError as e:
            self.stale_reason = f"telemetry file unavailable: {e}"
            return []
        age = time.time() - stat.st_mtime
        if age > self.stale_seconds:
            self.stale_reason = f"telemetry stale ({age:.1f}s old)"
            return []
        self.stale_reason = None

        ident = (stat.st_dev, stat.st_ino)
        if self._fh is None or ident != self._ident or stat.st_size < self._offset:
            self._reset(ident)

        if self._fh is None:
            return []
        self._fh.seek(self._offset)
        chunk = self._fh.read()
        self._offset = self._fh.tell()
        if not chunk:
            return []

        text = self._partial + chunk
        if "\n" not in text:
            self._partial = text
            return []
        complete, self._partial = text.rsplit("\n", 1)

        samples: List[TelemetrySample] = []
        for line in complete.split("\n"):
            stripped = line.strip()
            if not stripped:
                continue
            if self._resolved_fmt is None:
                if stripped.startswith("{"):
                    self._resolved_fmt = "jsonl"
                else:
                    columns = mangohud_columns(stripped)
                    if columns:
                        self._columns = columns
                        self._resolved_fmt = "mangohud_csv"
                        continue
                    self._resolved_fmt = "jsonl"

            sample: Optional[TelemetrySample] = None
            if self._resolved_fmt == "jsonl":
                sample = parse_jsonl_sample(stripped)
            elif self._resolved_fmt == "mangohud_csv":
                if self._columns is None:
                    self._columns = mangohud_columns(stripped)
                    continue
                sample = parse_mangohud_csv_sample(stripped, self._columns)
            if sample:
                self.last_sample_mono_ns = sample.mono_ns
                samples.append(sample)
        return samples


class TelemetryProvider:
    def __init__(self, config: Optional[dict] = None):
        self.state = TelemetryState()
        self._config = dict(config or {})
        self._reader: Optional[TelemetryFileReader] = None
        self._status_cache: Optional[dict] = None

    def _invalidate_status_cache(self) -> None:
        self._status_cache = None

    def configure(self, config: dict) -> TelemetryState:
        self._config = dict(config)
        if self._reader:
            self._reader.close()
            self._reader = None
        return self.probe()

    def status(self) -> dict:
        if self._status_cache is not None:
            return self._status_cache
        last = self.state.recent_windows[-1] if self.state.recent_windows else None
        age_ms = None
        if self._reader and self._reader.last_sample_mono_ns:
            age_ms = max(0.0, (time.monotonic_ns() - self._reader.last_sample_mono_ns) / 1_000_000)
        self.state.last_sample_age_ms = age_ms
        self._status_cache = {
            "available": self.state.available,
            "mode": self.state.mode,
            "detail": self.state.detail,
            "source": self.state.source,
            "path": self.state.path,
            "last_sample_age_ms": age_ms,
            "last_window": _window_to_dict(last) if last else None,
        }
        return self._status_cache

    def _activate_reader(self, path: str) -> None:
        if self._reader is not None:
            self._reader.close()
        fmt = str(self._config.get("telemetry_format", "auto") or "auto")
        stale_seconds = float(self._config.get("telemetry_stale_seconds", 5.0) or 5.0)
        self._reader = TelemetryFileReader(path, fmt, stale_seconds)
        self.state.available = True
        self.state.mode = "frametime"
        self.state.detail = "Validated frametime samples available"
        self.state.source = "mangohud" if path.lower().endswith(".csv") else "jsonl"
        self.state.path = path
        self._invalidate_status_cache()

    def refresh_if_stale(self) -> bool:
        """Re-run file discovery when the tracked telemetry file is stale/missing.

        MangoHud writes a new file per session; once the tracked file stops
        updating, switch to the freshest matching file instead of staying pinned
        to a dead path. Returns True when the active reader changed.
        """
        if not bool(self._config.get("telemetry_enabled", False)):
            return False
        fmt = str(self._config.get("telemetry_format", "auto") or "auto")
        stale_seconds = max(1.0, float(self._config.get("telemetry_stale_seconds", 5.0) or 5.0))
        preferred = str(self._config.get("telemetry_path", "") or "")

        if self._reader is not None:
            try:
                if (time.time() - self._reader.path.stat().st_mtime) <= stale_seconds:
                    return False
            except OSError:
                pass

        path = discover_telemetry_file(preferred, fmt, stale_seconds)
        if not path:
            return False
        if self._reader is not None and str(self._reader.path) == path:
            return False
        self._activate_reader(path)
        return True

    def probe(self) -> TelemetryState:
        enabled = bool(self._config.get("telemetry_enabled", False))
        fmt = str(self._config.get("telemetry_format", "auto") or "auto")
        stale_seconds = float(self._config.get("telemetry_stale_seconds", 5.0) or 5.0)
        preferred = str(self._config.get("telemetry_path", "") or "")

        if not enabled:
            self._reader = None
            self.state.available = False
            self.state.mode = "disabled"
            self.state.detail = "Telemetry source disabled"
            self.state.source = None
            self.state.path = None
        else:
            path = discover_telemetry_file(preferred, fmt, stale_seconds)
            if path:
                self._activate_reader(path)
            else:
                self._reader = None
                self.state.available = False
                self.state.mode = "limited"
                self.state.detail = f"No fresh telemetry file found (path={preferred or 'auto'}, format={fmt})"
                self.state.source = None
                self.state.path = None
        self._invalidate_status_cache()
        return self.state

    async def sample_window(
        self,
        target_fps: int,
        settle_seconds: float = SETTLE_SECONDS,
        sample_seconds: float = SAMPLE_SECONDS,
        cancel_check=None,
        record: bool = True,
    ) -> TelemetryWindow:
        self.refresh_if_stale()
        if self.state.available and self._reader is not None:
            await _sleep_interruptible(settle_seconds, cancel_check)
            self.refresh_if_stale()
        if not self.state.available or self._reader is None:
            window = TelemetryWindow(False, self.state.mode, 0, target_fps=target_fps, source=None)
            if record:
                self.state.push_window(window)
            self._invalidate_status_cache()
            return window

        samples: List[TelemetrySample] = []
        start = time.monotonic()
        stale_refresh_done = False
        while (time.monotonic() - start) < sample_seconds:
            if cancel_check and cancel_check():
                window = TelemetryWindow(False, "cancelled", len(samples), target_fps=target_fps, source=self.state.source)
                if record:
                    self.state.push_window(window)
                self._invalidate_status_cache()
                return window
            samples.extend(self._reader.read_new())
            if self._reader.stale_reason and not stale_refresh_done:
                stale_refresh_done = True
                if self.refresh_if_stale():
                    samples.extend(self._reader.read_new())
            await asyncio.sleep(0.2)

        fresh: list[float] = []
        now_ns = time.monotonic_ns()
        stale_ns = int(float(self._config.get("telemetry_stale_seconds", 5.0)) * 1_000_000_000)
        for sample in samples:
            if now_ns - sample.mono_ns <= stale_ns:
                fresh.append(sample.frametime_ms)
        window = analyze_frametimes_ms(fresh, target_fps)
        window.source = self.state.source
        if not window.valid and self._reader.stale_reason:
            window.reason = self._reader.stale_reason
        if record:
            self.state.push_window(window)
        self._invalidate_status_cache()
        return window

    async def test_source(self, target_fps: int, sample_seconds: float = 3.0, cancel_check=None) -> dict:
        if not self.state.available or self._reader is None:
            return {"ok": False, "status": self.status(), "window": None}
        window = await self.sample_window(
            target_fps,
            settle_seconds=0.0,
            sample_seconds=max(0.5, float(sample_seconds)),
            cancel_check=cancel_check,
            record=False,
        )
        return {
            "ok": bool(window.valid and window.sample_count >= MIN_SAMPLE_COUNT),
            "status": self.status(),
            "window": _window_to_dict(window),
        }

    def evaluate_recent(self, target_fps: int) -> dict:
        valid = [w for w in self.state.recent_windows if w.valid and w.target_fps == target_fps]
        if len(valid) < 2:
            return {"sustained_miss": False, "stable_headroom": False, "smoother": None}
        a, b = valid[-2], valid[-1]
        sustained_miss = bool(a.sustained_miss and b.sustained_miss) or (not a.target_met and not b.target_met)
        stable_headroom = len(valid) >= STABLE_HEADROOM_WINDOWS and all(w.stable_headroom for w in valid[-STABLE_HEADROOM_WINDOWS:])
        smoother = None
        if a.jitter_score and b.jitter_score and a.jitter_score > 0:
            smoother = (a.jitter_score - b.jitter_score) / a.jitter_score >= JITTER_IMPROVEMENT_THRESHOLD
        return {"sustained_miss": sustained_miss, "stable_headroom": stable_headroom, "smoother": smoother}


async def _sleep_interruptible(seconds: float, cancel_check=None) -> None:
    end = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < end:
        if cancel_check and cancel_check():
            return
        await asyncio.sleep(min(0.2, max(0.0, end - time.monotonic())))


def analyze_frametimes_ms(frametimes_ms: List[float], target_fps: int) -> TelemetryWindow:
    if not frametimes_ms or len(frametimes_ms) < MIN_SAMPLE_COUNT:
        return TelemetryWindow(valid=False, reason="insufficient_samples", sample_count=len(frametimes_ms), target_fps=target_fps)

    clean: list[float] = []
    for value in frametimes_ms:
        parsed = _finite_float(value)
        if parsed is not None and parsed > 0:
            clean.append(max(0.001, parsed))
    if len(clean) < MIN_SAMPLE_COUNT:
        return TelemetryWindow(valid=False, reason="insufficient_samples", sample_count=len(clean), target_fps=target_fps)

    avg_ft = statistics.fmean(clean)
    avg_fps = 1000.0 / avg_ft if avg_ft > 0 else 0.0
    sorted_ft = sorted(clean)
    idx = max(0, min(len(sorted_ft) - 1, int(0.95 * len(sorted_ft)) - 1))
    p95_ft = sorted_ft[idx]
    five_low_fps = 1000.0 / p95_ft if p95_ft > 0 else 0.0
    variance = statistics.pvariance(clean) if len(clean) > 1 else 0.0
    jitter = (variance ** 0.5 / avg_ft) if avg_ft > 0 else 0.0

    budget_ms = 1000.0 / max(1, target_fps)
    target_met = avg_ft <= budget_ms and p95_ft <= (budget_ms * FIVE_PERCENT_LOW_RATIO)
    stable_headroom = avg_ft <= (budget_ms * TARGET_MARGIN_RATIO)

    return TelemetryWindow(
        valid=True,
        reason="ok",
        sample_count=len(clean),
        avg_fps=avg_fps,
        avg_frametime_ms=avg_ft,
        five_percent_low_fps=five_low_fps,
        jitter_score=jitter,
        target_fps=target_fps,
        target_met=target_met,
        stable_headroom=stable_headroom,
        sustained_miss=not target_met,
    )


def _window_to_dict(window: Optional[TelemetryWindow]) -> Optional[dict]:
    if window is None:
        return None
    return {
        "valid": window.valid,
        "reason": window.reason,
        "sample_count": window.sample_count,
        "avg_fps": window.avg_fps,
        "avg_frametime_ms": window.avg_frametime_ms,
        "five_percent_low_fps": window.five_percent_low_fps,
        "jitter_score": window.jitter_score,
        "target_fps": window.target_fps,
        "target_met": window.target_met,
        "stable_headroom": window.stable_headroom,
        "sustained_miss": window.sustained_miss,
        "source": window.source,
    }
