"""Plattformübergreifender Ressourcen-Monitor (CPU & freier RAM) ohne externe Abhängigkeiten.

- Windows: Win32 API via ctypes (GlobalMemoryStatusEx + GetSystemTimes)
- Linux:   /proc/meminfo + /proc/stat
- macOS / Fallback: sichere Standardwerte
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading

if sys.platform == "win32":
    from ctypes import wintypes

# Schwellenwerte für den adaptiven Scheduler
LOW_RAM_BEFORE_LLM_MB = 2000.0   # < ~2,0 GB frei -> llama-server (~1,6 GB) nicht neu starten
LOW_RAM_WHILE_LOADED_MB = 850.0  # < ~0,85 GB frei trotz geladenem Modell -> KI drosseln / Regel-Fallback
COMFORTABLE_RAM_MB = 3400.0
DUAL_SLOT_RAM_MB = 4200.0
HIGH_CPU_PERCENT = 70.0
MEDIUM_CPU_PERCENT = 40.0


@dataclass(frozen=True)
class SystemResources:
    """Aktuelle Momentaufnahme von CPU-Auslastung und verfügbarem Arbeitsspeicher."""

    cpu_percent: float
    ram_available_mb: float
    ram_total_mb: float
    cpu_count: int


@dataclass(frozen=True)
class SchedulingBudget:
    """Abgeleitete Parallelität und Drosselung für den zweistufigen Analyse-Scheduler."""

    mode: str  # "fast" | "balanced" | "throttled" | "low_ram"
    fast_workers: int
    ai_workers: int
    ai_cooldown_ms: int
    allow_ai: bool


if sys.platform == "win32":
    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    def _ft_to_int(ft: _FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _read_windows_memory_mb() -> tuple[float, float]:
    if sys.platform != "win32":
        return 4096.0, 8192.0
    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            avail_mb = stat.ullAvailPhys / (1024.0 * 1024.0)
            total_mb = stat.ullTotalPhys / (1024.0 * 1024.0)
            return avail_mb, total_mb
    except Exception:
        pass
    return 4096.0, 8192.0


def _read_windows_cpu_ticks() -> tuple[int, int] | None:
    """Gibt (idle_ticks, total_ticks) via GetSystemTimes zurück."""
    if sys.platform != "win32":
        return None
    try:
        idle = _FILETIME()
        kernel = _FILETIME()
        user = _FILETIME()
        if ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            idle_t = _ft_to_int(idle)
            # Hinweis Win32: kernelTime beinhaltet bereits idleTime!
            total_t = _ft_to_int(kernel) + _ft_to_int(user)
            return idle_t, total_t
    except Exception:
        pass
    return None


def _parse_linux_meminfo(text: str) -> tuple[float, float]:
    """Parst /proc/meminfo -> (available_mb, total_mb)."""
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if parts and parts[0].isdigit():
            values[key.strip()] = int(parts[0])  # Werte in KiB

    total_kb = values.get("MemTotal", 0)
    avail_kb = values.get("MemAvailable", 0)
    if not avail_kb:
        avail_kb = values.get("MemFree", 0) + values.get("Buffers", 0) + values.get("Cached", 0)

    if total_kb > 0:
        return avail_kb / 1024.0, total_kb / 1024.0
    return 4096.0, 8192.0


def _read_linux_memory_mb(meminfo_path: Path = Path("/proc/meminfo")) -> tuple[float, float]:
    try:
        return _parse_linux_meminfo(meminfo_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return 4096.0, 8192.0


def _parse_linux_stat_cpu(text: str) -> tuple[int, int] | None:
    """Parst die erste 'cpu '-Zeile aus /proc/stat -> (idle_all, total)."""
    for line in text.splitlines():
        if line.startswith("cpu "):
            nums = [int(tok) for tok in line.split()[1:] if tok.isdigit()]
            if len(nums) >= 4:
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                total = sum(nums)
                return idle, total
            break
    return None


def _read_linux_cpu_ticks(stat_path: Path = Path("/proc/stat")) -> tuple[int, int] | None:
    try:
        return _parse_linux_stat_cpu(stat_path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def read_memory_mb() -> tuple[float, float]:
    """Gibt (ram_available_mb, ram_total_mb) für das aktuelle Betriebssystem zurück."""
    if sys.platform == "win32":
        return _read_windows_memory_mb()
    if sys.platform.startswith("linux"):
        return _read_linux_memory_mb()
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")
        total_pages = os.sysconf("SC_PHYS_PAGES")
        total_mb = (page_size * total_pages) / (1024.0 * 1024.0)
        return total_mb * 0.5, total_mb
    except Exception:
        return 4096.0, 8192.0


def recommended_llama_parallel_slots(ram_total_mb: float | None = None, cpu_count: int | None = None) -> int:
    """Bestimmt die sinnvolle Slot-Anzahl (--parallel) für eine einzelne llama-server-Instanz."""
    cores = cpu_count if cpu_count is not None else (os.cpu_count() or 4)
    if ram_total_mb is None:
        _, ram_total_mb = read_memory_mb()
    # 2 parallele Slots kosten nur wenige MB KV-Cache zusätzlich und beschleunigen Batches auf starken PCs
    if cores >= 6 and ram_total_mb >= 10000.0:
        return 2
    return 1


class ResourceMonitor:
    """Nicht-blockierender Sampler für System-CPU-Auslastung (%) und freien RAM (MB)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prev_ticks: tuple[int, int] | None = self._read_cpu_ticks()
        self._last_cpu_percent: float = 20.0

    @staticmethod
    def _read_cpu_ticks() -> tuple[int, int] | None:
        if sys.platform == "win32":
            return _read_windows_cpu_ticks()
        if sys.platform.startswith("linux"):
            return _read_linux_cpu_ticks()
        return None

    def sample(self) -> SystemResources:
        with self._lock:
            avail_mb, total_mb = read_memory_mb()
            cores = os.cpu_count() or 4

            cur_ticks = self._read_cpu_ticks()
            if cur_ticks is not None and self._prev_ticks is not None:
                prev_idle, prev_total = self._prev_ticks
                cur_idle, cur_total = cur_ticks
                d_total = cur_total - prev_total
                d_idle = cur_idle - prev_idle
                if d_total > 0:
                    busy = max(0, d_total - max(0, d_idle))
                    pct = max(0.0, min(100.0, (100.0 * busy) / d_total))
                    # Leichte Glättung gegen kurzfristige 100%-Spitzen
                    self._last_cpu_percent = round(0.65 * pct + 0.35 * self._last_cpu_percent, 1)
                self._prev_ticks = cur_ticks
            elif cur_ticks is not None:
                self._prev_ticks = cur_ticks

            return SystemResources(
                cpu_percent=self._last_cpu_percent,
                ram_available_mb=round(avail_mb, 1),
                ram_total_mb=round(total_mb, 1),
                cpu_count=cores,
            )


def compute_scheduling_budget(
    resources: SystemResources,
    *,
    llm_loaded: bool = False,
    max_ai_slots: int = 2,
    min_free_ram_before_llm_mb: float = LOW_RAM_BEFORE_LLM_MB,
) -> SchedulingBudget:
    """Berechnet dynamisch Worker-Anzahlen und Pacing anhand von CPU-Last und freiem RAM."""
    cpu = resources.cpu_percent
    avail = resources.ram_available_mb
    cores = max(1, resources.cpu_count)

    # 1. Kritisch wenig RAM -> OOM / Swapping aktiv verhindern!
    ram_threshold = LOW_RAM_WHILE_LOADED_MB if llm_loaded else min_free_ram_before_llm_mb
    if avail < ram_threshold:
        return SchedulingBudget(
            mode="low_ram",
            fast_workers=1 if avail < 700.0 else 2,
            ai_workers=0,
            ai_cooldown_ms=0,
            allow_ai=False,
        )

    # 2. Hohe CPU-Auslastung (>= 70%) -> sanft drosseln, PC bleibt bedienbar
    if cpu >= HIGH_CPU_PERCENT:
        return SchedulingBudget(
            mode="throttled",
            fast_workers=1,
            ai_workers=1,
            ai_cooldown_ms=450,
            allow_ai=True,
        )

    # 3. Entspanntes System (CPU < 40%, reichlich RAM) -> volle Geschwindigkeit
    if cpu < MEDIUM_CPU_PERCENT and avail >= COMFORTABLE_RAM_MB:
        fast_w = min(4, max(2, cores // 2))
        can_dual_ai = max_ai_slots >= 2 and cores >= 6 and avail >= DUAL_SLOT_RAM_MB
        return SchedulingBudget(
            mode="fast",
            fast_workers=fast_w,
            ai_workers=2 if can_dual_ai else 1,
            ai_cooldown_ms=0,
            allow_ai=True,
        )

    # 4. Mittlere Last -> ausgewogen
    return SchedulingBudget(
        mode="balanced",
        fast_workers=2,
        ai_workers=1,
        ai_cooldown_ms=100,
        allow_ai=True,
    )
