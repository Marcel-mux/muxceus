from __future__ import annotations

import asyncio
from pathlib import Path
from shutil import disk_usage
from typing import TypedDict

CPU_STAT = Path("/proc/stat")
MEMINFO = Path("/proc/meminfo")


class Capacity(TypedDict):
    used_bytes: int
    total_bytes: int


class HostTelemetry(TypedDict):
    cpu_percent: float | None
    ram: Capacity | None
    storage: Capacity | None


_cpu_percent: float | None = None


def _cpu_ticks() -> tuple[int, int] | None:
    try:
        with CPU_STAT.open() as stat:
            name, *values = stat.readline().split()
        ticks = [int(value) for value in values[:8]]
    except (OSError, ValueError):
        return None
    if name != "cpu" or len(ticks) < 5:
        return None
    # Guest time is already counted in user and nice time.
    return sum(ticks), ticks[3] + ticks[4]


def _cpu_load(before: tuple[int, int] | None, after: tuple[int, int] | None) -> float | None:
    if before is None or after is None:
        return None
    elapsed = after[0] - before[0]
    idle = after[1] - before[1]
    if elapsed <= 0 or not 0 <= idle <= elapsed:
        return None
    return round(100 * (elapsed - idle) / elapsed, 1)


async def sample_cpu() -> None:
    global _cpu_percent
    _cpu_percent = None
    previous = _cpu_ticks()
    while True:
        await asyncio.sleep(2)
        current = _cpu_ticks()
        _cpu_percent = _cpu_load(previous, current)
        previous = current


def _ram_usage() -> Capacity | None:
    try:
        values = {}
        for line in MEMINFO.read_text().splitlines():
            field, _, value = line.partition(":")
            if field in {"MemTotal", "MemAvailable"}:
                values[field] = int(value.split()[0]) * 1024
        total, available = values["MemTotal"], values["MemAvailable"]
    except (OSError, ValueError, IndexError, KeyError):
        return None
    if total <= 0 or not 0 <= available <= total:
        return None
    return {"used_bytes": total - available, "total_bytes": total}


def _root_storage_usage() -> Capacity | None:
    try:
        usage = disk_usage("/")
    except OSError:
        return None
    if usage.total <= 0:
        return None
    return {"used_bytes": usage.used, "total_bytes": usage.total}


def read_host_telemetry() -> HostTelemetry:
    return {
        "cpu_percent": _cpu_percent,
        "ram": _ram_usage(),
        "storage": _root_storage_usage(),
    }
