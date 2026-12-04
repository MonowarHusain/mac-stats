#!/usr/bin/env python3
"""mac-stats v1.0 — Lightweight local telemetry for macOS."""

from __future__ import annotations

import argparse
import fcntl
import gc
import heapq
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import plistlib
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from contextlib import nullcontext
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psutil
import rumps

try:
    import objc  # type: ignore
except Exception:
    objc = None  # type: ignore

try:
    from Foundation import NSRunLoop, NSRunLoopCommonModes  # type: ignore
except Exception:
    NSRunLoop = None  # type: ignore
    NSRunLoopCommonModes = None  # type: ignore

APP_NAME = "mac-stats"
APP_VERSION = "1.1.0"
VERSION = APP_VERSION
APP_VENDOR = "iMono"
APP_VENDOR_URL = "https://imono.pro.bd"
APP_REPO_URL = "https://github.com/MonowarHusain/mac-stats"


def _ensure_macos_path() -> None:
    """Ensure standard macOS system and Homebrew paths exist when launched from Finder."""
    required = ["/usr/sbin", "/sbin", "/usr/bin", "/bin", "/opt/homebrew/bin"]
    current = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    for entry in required:
        if entry not in current:
            current.append(entry)
    os.environ["PATH"] = os.pathsep.join(current)


def resource_path(rel_path: str) -> Path:
    """Resolve bundled asset paths in both PyInstaller frozen and source runs."""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parent
    return base / rel_path


LOGGER = logging.getLogger("mac-stats")


def configure_logging() -> logging.Logger:
    """Configure rotating file logger at ~/.mac-stats/mac-stats.log."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    if not any(isinstance(h, RotatingFileHandler) for h in LOGGER.handlers):
        handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=1_048_576,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    return LOGGER


_ensure_macos_path()
BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 4598
PORT_FALLBACK_MAX = 4610
BIND_PORT = DEFAULT_PORT
ALLOWED_HOSTS = {f"{BIND_HOST}:{BIND_PORT}", f"localhost:{BIND_PORT}"}
FAST_INTERVAL_SEC = 2.0
UI_REFRESH_INTERVAL_SEC = 1.5
PROCESS_INTERVAL_SEC = 5.0
BATTERY_INTERVAL_SEC = 5.0
MEDIUM_INTERVAL_SEC = 5.0
SLOW_INTERVAL_SEC = 60.0
SPIKE_GUARD_MAX_DT_SEC = 10.0
MIN_DT_SEC = 0.5
LOCK_DIR = Path.home() / ".mac-stats"
LOCK_FILE = LOCK_DIR / "mac-stats.lock"
LOG_FILE = LOCK_DIR / "mac-stats.log"
CONFIG_FILE = LOCK_DIR / "config.json"
HISTORY_DB = LOCK_DIR / "history.db"
HISTORY_RETENTION_DAYS = 365
LAUNCH_AGENT_LABEL = "com.imono.mac-stats"
LAUNCH_AGENT_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
ALLOWED_REFRESH_SECS = (1.5, 2.0, 3.0, 5.0)
ALERT_COOLDOWN_SEC = 300.0
DEFAULT_TIMEZONES = ["Asia/Dhaka", "America/New_York", "Europe/London", "UTC"]
THERMAL_LABELS = {0: "Nominal", 1: "Fair", 2: "Serious", 3: "Critical"}
THERMAL_RANK = {label: rank for rank, label in THERMAL_LABELS.items()}

# Shared thread-safe telemetry snapshot read by both the 1.5s Cocoa UI timer and /api/stats.
STATE_LOCK = threading.RLock()
STATE: Dict[str, Any] = {}

_VM_PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
_VM_COMPRESSED_RE = re.compile(r"Pages occupied by compressor:\s+(\d+)")
SPARK_BARS = "▁▂▃▄▅▆▇█"


def sparkline(values: List[float], min_val: float = 0.0, max_val: Optional[float] = None) -> str:
    """Render numeric samples as a compact Unicode bar sparkline using ▁▂▃▄▅▆▇█."""
    if not values:
        return "▁" * 8
    hi = float(max_val) if max_val is not None else max(float(v) for v in values)
    lo = float(min_val)
    if hi <= lo:
        return SPARK_BARS[0] * len(values)
    span = hi - lo
    out: List[str] = []
    for raw in values:
        ratio = max(0.0, min(1.0, (float(raw) - lo) / span))
        idx = min(len(SPARK_BARS) - 1, int(round(ratio * (len(SPARK_BARS) - 1))))
        out.append(SPARK_BARS[idx])
    return "".join(out)


def _to_signed_64(value: Optional[int]) -> Optional[int]:
    """Convert an unsigned 64-bit integer from IORegistry to signed."""
    if value is None:
        return None
    if value > (2**63 - 1):
        value -= 2**64
    return value


def _run_cmd(args: List[str], timeout: float = 1.5) -> Optional[bytes]:
    """Run a local read-only system command safely without shell."""
    try:
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout)
    except (subprocess.SubprocessError, OSError):
        return None


def parse_vm_stat(
    text: str,
    total_bytes: int,
    default_page_size: int = 16384,
) -> Optional[Dict[str, Any]]:
    """Parse vm_stat output into Activity Monitor-calibrated RAM bytes and binary GiB."""
    if not text or not text.strip():
        return None
    page_match = _VM_PAGE_SIZE_RE.search(text)
    page_size = int(page_match.group(1)) if page_match else default_page_size

    counters: Dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        val_clean = val.strip().rstrip(".")
        if val_clean.isdigit():
            counters[key.strip().strip('"')] = int(val_clean)

    required = ("Pages active", "Pages wired down", "Pages occupied by compressor")
    if not all(k in counters for k in required):
        return None

    active_pages = counters["Pages active"]
    wired_pages = counters["Pages wired down"]
    compressed_pages = counters["Pages occupied by compressor"]
    free_pages = counters.get("Pages free", 0)
    speculative_pages = counters.get("Pages speculative", 0)
    purgeable_pages = counters.get("Pages purgeable", 0)

    if "Anonymous pages" in counters:
        app_pages = max(0, counters["Anonymous pages"] - purgeable_pages)
    else:
        app_pages = active_pages

    app_bytes = app_pages * page_size
    wired_bytes = wired_pages * page_size
    compressed_bytes = compressed_pages * page_size
    used_bytes = app_bytes + wired_bytes + compressed_bytes
    raw_free_bytes = (free_pages + speculative_pages) * page_size
    free_bytes = max(0, total_bytes - used_bytes) if total_bytes > 0 else raw_free_bytes
    used_pct = round(min(100.0, (used_bytes / float(total_bytes)) * 100.0), 1) if total_bytes > 0 else 0.0

    gb_div = 1024 ** 3
    return {
        "page_size": page_size,
        "app_bytes": app_bytes,
        "wired_bytes": wired_bytes,
        "compressed_bytes": compressed_bytes,
        "used_bytes": used_bytes,
        "free_bytes": free_bytes,
        "raw_free_bytes": raw_free_bytes,
        "active_bytes": active_pages * page_size,
        "app_gb": round(app_bytes / gb_div, 2),
        "wired_gb": round(wired_bytes / gb_div, 2),
        "compressed_gb": round(compressed_bytes / gb_div, 2),
        "used_gb": round(used_bytes / gb_div, 2),
        "free_gb": round(free_bytes / gb_div, 2),
        "used_pct": used_pct,
    }


def _read_compressed_bytes() -> int:
    """Read macOS compressed memory footprint from vm_stat."""
    raw = _run_cmd(["vm_stat"])
    if not raw:
        return 0
    text = raw.decode("utf-8", errors="replace")
    parsed = parse_vm_stat(text, total_bytes=0, default_page_size=os.sysconf("SC_PAGESIZE"))
    if parsed is not None:
        return int(parsed["compressed_bytes"])
    page_match = _VM_PAGE_SIZE_RE.search(text)
    comp_match = _VM_COMPRESSED_RE.search(text)
    if not comp_match:
        return 0
    page_size = int(page_match.group(1)) if page_match else os.sysconf("SC_PAGESIZE")
    return int(comp_match.group(1)) * page_size


def _read_ioreg_battery() -> Optional[Dict[str, Any]]:
    """Query AppleSmartBattery via ioreg plist output; returns None on desktops."""
    raw = _run_cmd(["ioreg", "-rn", "AppleSmartBattery", "-a"])
    if not raw or not raw.strip():
        return None
    try:
        entries = plistlib.loads(raw)
    except Exception:
        return None
    if not isinstance(entries, list) or not entries:
        return None
    entry = entries[0]
    if not isinstance(entry, dict) or entry.get("BatteryInstalled") is False:
        return None
    return entry


def _format_uptime(seconds: int) -> str:
    """Format uptime seconds into compact Xd Xh Xm string."""
    days, rem = divmod(max(0, seconds), 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def collect_cpu(proc_counts: Optional[Tuple[int, int]] = None) -> Dict[str, Any]:
    """Collect CPU utilization, user/system/idle split, per-core %, load averages, and uptime."""
    times = psutil.cpu_times_percent(interval=None)
    user = round(float(times.user), 1)
    system = round(float(times.system), 1)
    idle = round(float(times.idle), 1)
    nice = float(getattr(times, "nice", 0.0))
    total = round(min(100.0, max(0.0, times.user + times.system + nice)), 1)
    per_core = [round(float(val), 1) for val in psutil.cpu_percent(interval=None, percpu=True)]
    try:
        load_1, load_5, load_15 = (round(x, 2) for x in os.getloadavg())
    except OSError:
        load_1, load_5, load_15 = 0.0, 0.0, 0.0

    uptime_sec = collect_uptime_seconds()
    if proc_counts is not None:
        proc_cnt, thread_cnt = proc_counts
    else:
        proc_cnt, thread_cnt = len(psutil.pids()), 0

    return {
        "total_percent": total,
        "user_percent": user,
        "system_percent": system,
        "idle_percent": idle,
        "per_core": per_core,
        "logical_cores": psutil.cpu_count(logical=True) or len(per_core),
        "physical_cores": psutil.cpu_count(logical=False) or len(per_core),
        "load_avg": [load_1, load_5, load_15],
        "uptime_seconds": uptime_sec,
        "uptime_text": _format_uptime(uptime_sec),
        "process_count": proc_cnt,
        "thread_count": thread_cnt,
    }


def collect_memory_pressure() -> Tuple[str, int]:
    """Read macOS memory pressure via sysctl kern.memorystatus_vm_pressure_level."""
    raw = _run_cmd(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], timeout=1.0)
    if not raw:
        return "Normal", 1
    try:
        level = int(raw.decode("utf-8", errors="replace").strip())
    except ValueError:
        return "Normal", 1
    if level >= 4:
        return "Critical", level
    if level >= 2:
        return "Warn", level
    return "Normal", level


def collect_memory() -> Dict[str, Any]:
    """Collect Activity Monitor-calibrated macOS RAM (App, Wired, Compressed, Used, Free) & Swap."""
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    pressure_label, pressure_raw = collect_memory_pressure()
    total = int(vm.total)
    active = int(getattr(vm, "active", 0))
    inactive = int(getattr(vm, "inactive", 0))
    gb_div = 1024 ** 3

    raw_vm = _run_cmd(["vm_stat"])
    vm_text = raw_vm.decode("utf-8", errors="replace") if raw_vm else ""
    parsed = parse_vm_stat(vm_text, total_bytes=total, default_page_size=os.sysconf("SC_PAGESIZE"))

    if parsed is not None:
        wired = int(parsed["wired_bytes"])
        compressed = int(parsed["compressed_bytes"])
        used_honest = int(parsed["used_bytes"])
        available = int(parsed["free_bytes"])
        used_pct = float(parsed["used_pct"])
        app_gb = float(parsed["app_gb"])
        wired_gb = float(parsed["wired_gb"])
        compressed_gb = float(parsed["compressed_gb"])
        free_gb = float(parsed["free_gb"])
        used_gb = float(parsed["used_gb"])
        active = int(parsed["active_bytes"])
    else:
        available = int(vm.available)
        used_honest = max(0, total - available)
        wired = int(getattr(vm, "wired", 0))
        compressed = 0
        used_pct = round(((total - available) / total) * 100.0, 1) if total > 0 else 0.0
        app_bytes = max(0, used_honest - wired) if wired <= used_honest else active
        app_gb = round(app_bytes / gb_div, 2)
        wired_gb = round(wired / gb_div, 2)
        compressed_gb = 0.0
        free_gb = round(available / gb_div, 2)
        used_gb = round(used_honest / gb_div, 2)

    swap_mb = round(float(swap.used) / (1024 ** 2), 1)

    if total > 0:
        free_ratio = max(0.0, min(1.0, available / float(total)))
        comp_ratio = max(0.0, min(1.0, compressed / float(total)))
    else:
        free_ratio, comp_ratio = 1.0, 0.0
    raw_ratio = min(1.0, max(0.0, 0.55 * (1.0 - free_ratio) + 0.45 * comp_ratio))
    if pressure_raw >= 4:
        pressure_pct = round(max(85.0, min(100.0, 85.0 + raw_ratio * 15.0)), 1)
    elif pressure_raw >= 2:
        pressure_pct = round(max(60.0, min(84.0, 60.0 + raw_ratio * 24.0)), 1)
    else:
        pressure_pct = round(min(59.0, max(5.0, raw_ratio * 65.0)), 1)

    return {
        "total": total,
        "available": available,
        "used": used_honest,
        "used_pct": used_pct,
        "used_percent": used_pct,
        "used_gb": used_gb,
        "free_gb": free_gb,
        "app_gb": app_gb,
        "wired_gb": wired_gb,
        "compressed_gb": compressed_gb,
        "active": active,
        "wired": wired,
        "compressed": compressed,
        "inactive": inactive,
        "pressure": pressure_label,
        "pressure_level": pressure_label,
        "pressure_raw": pressure_raw,
        "pressure_pct": pressure_pct,
        "swap_used": int(swap.used),
        "swap_total": int(swap.total),
        "swap_mb": swap_mb,
        "swap_percent": round(float(swap.percent), 1),
        "swap_sin_bytes": int(swap.sin),
        "swap_sout_bytes": int(swap.sout),
        "swap_in_mb_s": 0.0,
        "swap_out_mb_s": 0.0,
    }


def collect_battery() -> Dict[str, Any]:
    """Collect AppleSmartBattery metrics via ioreg plistlib with psutil fallback."""
    ioreg = _read_ioreg_battery()
    ps_batt = psutil.sensors_battery()

    if ioreg is None and ps_batt is None:
        return {
            "present": False,
            "has_battery": False,
            "percent": None,
            "source": "AC Power",
            "power_source": "AC",
            "plugged_in": True,
            "charging": False,
            "charge_hold_80": False,
            "status": "AC Only",
            "state": "ac_only",
            "state_label": "AC Only",
            "cycle_count": None,
            "max_capacity_mah": None,
            "design_capacity_mah": None,
            "health_pct": None,
            "health_percent": None,
            "power_w": 0.0,
            "watts": 0.0,
            "current_ma": 0,
            "amperage_ma": 0,
            "voltage_mv": 0,
            "voltage_v": 0.0,
            "temp_c": None,
            "temp_f": None,
            "temperature_c": None,
            "system_watts": None,
            "adapter_watts": 0,
            "adapter": {
                "is_charging": False,
                "watts_max": 0,
                "voltage_v": 0.0,
                "current_ma": 0,
                "power_w": 0.0,
            },
            "time_remaining_min": None,
            "time_remaining": "--",
            "time_remaining_text": "--",
        }

    plugged_in = bool(ioreg.get("ExternalConnected")) if ioreg is not None and "ExternalConnected" in ioreg else bool(ps_batt and ps_batt.power_plugged)
    is_charging = bool(ioreg.get("IsCharging")) if ioreg is not None else False

    percent: Optional[float] = None
    if ioreg is not None:
        curr_cap = ioreg.get("CurrentCapacity")
        max_cap = ioreg.get("MaxCapacity")
        if max_cap == 100 and curr_cap is not None:
            percent = round(float(curr_cap), 1)
        elif ps_batt is not None:
            percent = round(float(ps_batt.percent), 1)
        elif curr_cap is not None and max_cap:
            percent = round((float(curr_cap) / float(max_cap)) * 100.0, 1)
    elif ps_batt is not None:
        percent = round(float(ps_batt.percent), 1)

    if is_charging:
        state = "charging"
        status = "Charging"
        state_label = "Charging"
        charge_hold_80 = False
    elif plugged_in and percent is not None and percent < 100.0:
        state = "hold_ac"
        status = "On hold"
        state_label = "On Hold (AC)"
        charge_hold_80 = 78.0 <= percent <= 82.0
    elif plugged_in and percent is not None and percent >= 100.0:
        state = "charged"
        status = "Charged"
        state_label = "Charged (AC)"
        charge_hold_80 = False
    else:
        state = "discharging"
        status = "Discharging"
        state_label = "Discharging"
        charge_hold_80 = False

    cycle_count: Optional[int] = None
    max_capacity_mah: Optional[int] = None
    design_capacity_mah: Optional[int] = None
    health_pct: Optional[float] = None
    power_w: float = 0.0
    current_ma: int = 0
    voltage_mv: int = 0
    voltage_v: float = 0.0
    temp_c: Optional[float] = None
    temp_f: Optional[float] = None
    system_watts: Optional[float] = None
    adapter_watts: int = 0
    adapter_info: Dict[str, Any] = {
        "is_charging": is_charging,
        "watts_max": 0,
        "voltage_v": 0.0,
        "current_ma": 0,
        "power_w": 0.0,
    }
    time_remaining_min: Optional[int] = None

    if ioreg is not None:
        if ioreg.get("CycleCount") is not None:
            cycle_count = int(ioreg["CycleCount"])

        batt_data = ioreg.get("BatteryData") or {}
        design_cap = ioreg.get("DesignCapacity") or batt_data.get("DesignCapacity")
        raw_max_cap = (
            ioreg.get("AppleRawMaxCapacity")
            or ioreg.get("NominalChargeCapacity")
            or batt_data.get("NominalChargeCapacity")
            or batt_data.get("FullChargeCapacity")
        )
        if design_cap is not None:
            design_capacity_mah = int(design_cap)
        if raw_max_cap is not None:
            max_capacity_mah = int(raw_max_cap)

        if design_capacity_mah and max_capacity_mah and design_capacity_mah > 0:
            health_pct = round(min(100.0, (max_capacity_mah / float(design_capacity_mah)) * 100.0), 1)
        elif ioreg.get("MaxCapacity") is not None and float(ioreg["MaxCapacity"]) <= 100.0:
            health_pct = round(float(ioreg["MaxCapacity"]), 1)

        raw_voltage = ioreg.get("Voltage")
        voltage_mv = int(raw_voltage) if raw_voltage is not None else 0
        voltage_v = round(voltage_mv / 1000.0, 2) if voltage_mv > 0 else 0.0
        amp_raw = ioreg.get("InstantAmperage")
        if amp_raw is None:
            amp_raw = ioreg.get("Amperage")
        if amp_raw is not None:
            current_ma = int(_to_signed_64(int(amp_raw)) or 0)

        if voltage_mv > 0 and current_ma != 0:
            power_w = round((voltage_mv / 1000.0) * (current_ma / 1000.0), 2)

        temp_raw = ioreg.get("Temperature")
        if temp_raw is None:
            temp_raw = batt_data.get("Temperature")
        if isinstance(temp_raw, (int, float)) and temp_raw > 0:
            temp_c = round(float(temp_raw) / 100.0, 1)
            temp_f = round((temp_c * 9.0 / 5.0) + 32.0, 1)

        telemetry = ioreg.get("PowerTelemetryData") or {}
        if telemetry.get("SystemLoad") is not None:
            system_watts = round(abs(float(telemetry["SystemLoad"])) / 1000.0, 1)

        adapter = ioreg.get("AdapterDetails") or {}
        if plugged_in:
            watts_max = int(adapter.get("Watts") or 0)
            adapter_watts = watts_max
            adp_v_mv = telemetry.get("SystemVoltageIn") or adapter.get("AdapterVoltage") or 0
            adp_v = round(float(adp_v_mv) / 1000.0, 2) if adp_v_mv else 0.0
            adp_ma = int(
                telemetry.get("SystemCurrentIn")
                if telemetry.get("SystemCurrentIn") is not None
                else (adapter.get("Current") or 0)
            )
            if telemetry.get("SystemPowerIn") is not None:
                adp_w = round(float(telemetry["SystemPowerIn"]) / 1000.0, 2)
            else:
                adp_w = round(adp_v * (adp_ma / 1000.0), 2)
            adapter_info = {
                "is_charging": is_charging,
                "watts_max": watts_max,
                "voltage_v": adp_v,
                "current_ma": adp_ma,
                "power_w": adp_w,
            }

        raw_tte = ioreg.get("AvgTimeToEmpty")
        if raw_tte is None:
            raw_tte = batt_data.get("AvgTimeToEmpty")
        if raw_tte is None:
            raw_tte = ioreg.get("TimeRemaining")
        if raw_tte is not None:
            tte_int = int(raw_tte)
            if 0 < tte_int < 65535:
                time_remaining_min = tte_int
    elif ps_batt is not None:
        secs = getattr(ps_batt, "secsleft", None)
        if isinstance(secs, (int, float)) and secs > 0:
            time_remaining_min = int(secs // 60)

    if time_remaining_min is not None:
        hrs, mins = divmod(time_remaining_min, 60)
        time_remaining_text = f"{hrs}h {mins:02d}m" if hrs > 0 else f"{mins}m"
    elif state in ("charging", "discharging"):
        time_remaining_text = "Calculating..."
    else:
        time_remaining_text = "--"

    return {
        "present": True,
        "has_battery": True,
        "percent": percent,
        "source": "AC Power" if plugged_in else "Battery",
        "power_source": "AC" if plugged_in else "Battery",
        "plugged_in": plugged_in,
        "charging": is_charging,
        "charge_hold_80": charge_hold_80,
        "status": status,
        "state": state,
        "state_label": state_label,
        "cycle_count": cycle_count,
        "max_capacity_mah": max_capacity_mah,
        "design_capacity_mah": design_capacity_mah,
        "health_pct": health_pct,
        "health_percent": health_pct,
        "power_w": power_w,
        "watts": round(power_w, 1),
        "current_ma": current_ma,
        "amperage_ma": current_ma,
        "voltage_mv": voltage_mv,
        "voltage_v": voltage_v,
        "temp_c": temp_c,
        "temp_f": temp_f,
        "temperature_c": temp_c,
        "system_watts": system_watts,
        "adapter_watts": adapter_watts,
        "adapter": adapter_info,
        "time_remaining_min": time_remaining_min,
        "time_remaining": time_remaining_text,
        "time_remaining_text": time_remaining_text,
    }


def collect_top_processes(limit: int = 8) -> Dict[str, Any]:
    """Collect top processes by CPU and RSS plus active process/thread totals without cmdline."""
    entries: List[Dict[str, Any]] = []
    proc_count = 0
    thread_count = 0
    # Only request pid, name, cpu_percent, memory_info, and num_threads (batched oneshot) — never cmdline.
    for proc in psutil.process_iter(attrs=["pid", "name", "cpu_percent", "memory_info", "num_threads"]):
        try:
            info = proc.info
            pid = int(info["pid"])
            proc_count += 1
            n_threads = info.get("num_threads")
            if isinstance(n_threads, int) and n_threads > 0:
                thread_count += n_threads
            if pid == 0:
                continue
            name = info.get("name") or f"pid-{pid}"
            mem = info.get("memory_info")
            rss = int(mem.rss) if mem is not None else 0
            cpu_raw = info.get("cpu_percent")
            cpu_pct = round(float(cpu_raw if cpu_raw is not None else 0.0), 1)
            entries.append(
                {
                    "pid": pid,
                    "name": str(name),
                    "cpu_percent": cpu_pct,
                    "rss": rss,
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    by_cpu = heapq.nlargest(limit, entries, key=lambda p: (p["cpu_percent"], p["rss"]))
    by_ram = heapq.nlargest(limit, entries, key=lambda p: (p["rss"], p["cpu_percent"]))
    return {
        "by_cpu": by_cpu,
        "by_ram": by_ram,
        "process_count": proc_count,
        "thread_count": thread_count,
    }


def collect_disk_smart() -> str:
    """Read root volume SMART status from diskutil info /."""
    raw = _run_cmd(["diskutil", "info", "/"], timeout=2.5)
    if not raw:
        return "Unknown"
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if "SMART Status:" in line:
            return line.split(":", 1)[1].strip() or "Unknown"
    return "Unknown"


def collect_disk_volumes(root_smart: Optional[str] = None) -> List[Dict[str, Any]]:
    """Enumerate mounted physical/external volumes, filtering /System/Volumes/* snapshots."""
    volumes: List[Dict[str, Any]] = []
    seen_mounts: set = set()
    gb_div = 1000 ** 3
    for part in psutil.disk_partitions(all=False):
        mount = part.mountpoint
        if not mount or mount in seen_mounts:
            continue
        if mount.startswith("/System/Volumes/") or mount.startswith("/dev"):
            continue
        if part.fstype in ("devfs", "autofs", "nullfs"):
            continue
        try:
            usage = psutil.disk_usage(mount)
        except OSError:
            continue
        total = int(usage.total)
        free = int(usage.free)
        used = max(0, total - free) if mount == "/" else int(usage.used)
        if total <= 0:
            continue
        seen_mounts.add(mount)
        volumes.append(
            {
                "mount": mount,
                "device": part.device,
                "fstype": part.fstype,
                "total_gb": round(total / gb_div, 1),
                "used_gb": round(used / gb_div, 1),
                "free_gb": round(free / gb_div, 1),
                "used_percent": round((used / total) * 100.0, 1),
                "smart_status": root_smart if mount == "/" else None,
            }
        )
    volumes.sort(key=lambda v: (0 if v["mount"] == "/" else 1, v["mount"]))
    return volumes


def collect_disk_raw() -> Dict[str, Any]:
    """Collect root APFS volume capacity and cumulative disk I/O counters."""
    usage = psutil.disk_usage("/")
    total = int(usage.total)
    free = int(usage.free)
    used = max(0, total - free)
    io_counters = psutil.disk_io_counters()
    read_bytes = int(io_counters.read_bytes) if io_counters else 0
    write_bytes = int(io_counters.write_bytes) if io_counters else 0
    read_count = int(io_counters.read_count) if io_counters else 0
    write_count = int(io_counters.write_count) if io_counters else 0
    gb_div = 1000 ** 3
    return {
        "mount": "/",
        "total": total,
        "used": used,
        "free": free,
        "total_gb": round(total / gb_div, 1),
        "used_gb": round(used / gb_div, 1),
        "free_gb": round(free / gb_div, 1),
        "used_percent": round((used / total) * 100.0, 1) if total > 0 else 0.0,
        "read_bytes": read_bytes,
        "write_bytes": write_bytes,
        "read_count": read_count,
        "write_count": write_count,
    }


def collect_network_raw() -> Dict[str, Any]:
    """Collect active physical interface (e.g. en0) counters, local IPv4/IPv6, and utun* VPN status."""
    per_nic = psutil.net_io_counters(pernic=True) or {}
    if_stats = psutil.net_if_stats() or {}
    if_addrs = psutil.net_if_addrs() or {}

    bytes_sent = 0
    bytes_recv = 0
    active_en: List[str] = []
    lan_ip: Optional[str] = None
    lan_ipv6: Optional[str] = None
    primary_iface: Optional[str] = None

    for nic in per_nic:
        if not nic.startswith("en"):
            continue
        stats = if_stats.get(nic)
        if stats and stats.isup:
            active_en.append(nic)

    # Prefer en0 for primary LAN IPv4/IPv6, falling back to any active en* interface.
    ordered_en = sorted(active_en, key=lambda n: (0 if n == "en0" else 1, n))
    for nic in ordered_en:
        for addr in if_addrs.get(nic, []):
            if addr.family == socket.AF_INET and addr.address and not addr.address.startswith("127."):
                lan_ip = addr.address
                primary_iface = nic
                break
        if lan_ip:
            break

    if primary_iface is None:
        if ordered_en:
            primary_iface = ordered_en[0]
        elif "en0" in per_nic:
            primary_iface = "en0"

    if primary_iface and primary_iface in per_nic:
        bytes_sent = int(per_nic[primary_iface].bytes_sent)
        bytes_recv = int(per_nic[primary_iface].bytes_recv)

    if primary_iface:
        fallback_v6: Optional[str] = None
        for addr in if_addrs.get(primary_iface, []):
            if addr.family == socket.AF_INET6 and addr.address:
                clean_v6 = addr.address.split("%", 1)[0]
                if not clean_v6.startswith("fe80:") and not clean_v6 == "::1":
                    lan_ipv6 = clean_v6
                    break
                if fallback_v6 is None:
                    fallback_v6 = clean_v6
        if lan_ipv6 is None:
            lan_ipv6 = fallback_v6

    # macOS keeps idle utun0..3 up with fe80:: link-local addresses; check for routed tunnel IPs.
    vpn_ifaces: List[str] = []
    for nic, addrs in if_addrs.items():
        if not nic.startswith("utun"):
            continue
        stats = if_stats.get(nic)
        if not (stats and stats.isup):
            continue
        has_routed_ip = any(
            (a.family == socket.AF_INET)
            or (a.family == socket.AF_INET6 and not a.address.startswith("fe80:"))
            for a in addrs
        )
        if has_routed_ip:
            vpn_ifaces.append(nic)

    return {
        "bytes_sent": bytes_sent,
        "bytes_recv": bytes_recv,
        "primary_interface": primary_iface or "--",
        "lan_ip": lan_ip or "Offline",
        "lan_ipv6": lan_ipv6 or "--",
        "interfaces": sorted(active_en),
        "vpn_active": bool(vpn_ifaces),
        "vpn_interfaces": sorted(vpn_ifaces),
    }


def collect_connection_counts() -> Dict[str, int]:
    """Count active TCP and UDP internet sockets via netstat without root."""
    tcp_count = 0
    udp_count = 0
    raw_tcp = _run_cmd(["netstat", "-an", "-p", "tcp"], timeout=1.5)
    if raw_tcp:
        tcp_count = sum(1 for ln in raw_tcp.decode("utf-8", errors="replace").splitlines() if ln.startswith("tcp"))
    raw_udp = _run_cmd(["netstat", "-an", "-p", "udp"], timeout=1.5)
    if raw_udp:
        udp_count = sum(1 for ln in raw_udp.decode("utf-8", errors="replace").splitlines() if ln.startswith("udp"))
    return {"tcp": tcp_count, "udp": udp_count}


def collect_listening_ports(limit: int = 30) -> List[Dict[str, Any]]:
    """Parse lsof for active TCP LISTEN sockets without reading process cmdline."""
    raw = _run_cmd(["lsof", "-iTCP", "-sTCP:LISTEN", "-n", "-P"], timeout=3.0)
    if not raw:
        return []
    text = raw.decode("utf-8", errors="replace")
    seen: set = set()
    ports: List[Dict[str, Any]] = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 9:
            continue
        cmd = parts[0].replace("\\x20", " ")
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        name_field = parts[-2] if parts[-1] == "(LISTEN)" else parts[-1]
        if ":" not in name_field:
            continue
        host_part, port_str = name_field.rsplit(":", 1)
        try:
            port = int(port_str)
        except ValueError:
            continue
        key = (pid, port)
        if key in seen:
            continue
        seen.add(key)
        ports.append(
            {
                "pid": pid,
                "command": cmd,
                "port": port,
                "address": host_part.strip("[]") or "*",
            }
        )
    ports.sort(key=lambda item: (item["port"], item["pid"]))
    return ports[:limit]


def default_config() -> Dict[str, Any]:
    """Return default user configuration for mac-stats."""
    return {
        "timezones": list(DEFAULT_TIMEZONES),
        "refresh_sec": 1.5,
        "pill": {
            "cpu": True,
            "gpu": False,
            "ram": True,
            "net": False,
            "bat": True,
            "clock": False,
        },
        "alerts": {
            "enabled": True,
            "cpu_threshold": 85,
            "ram_threshold": 85,
            "battery_low": 20,
        },
    }


def _normalize_pill_dict(raw_pill: Dict[str, Any], base_pill: Dict[str, bool]) -> Dict[str, bool]:
    out = dict(base_pill)
    for k, v in raw_pill.items():
        norm_k = "bat" if k == "battery" else k
        if norm_k in out and isinstance(v, bool):
            out[norm_k] = v
    return out


def validate_and_merge_config(current_cfg: Dict[str, Any], patch: Any) -> Dict[str, Any]:
    """Validate incoming config patch strictly and merge with current config."""
    if not isinstance(patch, dict):
        raise ValueError("Config payload must be a JSON object")

    merged = json.loads(json.dumps(current_cfg))
    allowed_top = {"pill", "refresh_sec", "timezones", "alerts"}
    unknown = set(patch.keys()) - allowed_top
    if unknown:
        raise ValueError(f"Unsupported config field(s): {', '.join(sorted(unknown))}")

    if "pill" in patch:
        raw_pill = patch["pill"]
        if not isinstance(raw_pill, dict):
            raise ValueError("'pill' must be an object")
        valid_pill_keys = {"cpu", "gpu", "ram", "net", "bat", "battery", "clock"}
        for k, v in raw_pill.items():
            if k not in valid_pill_keys:
                raise ValueError(f"Unsupported pill key: {k}")
            if not isinstance(v, bool):
                raise ValueError(f"Pill toggle '{k}' must be boolean")
        merged["pill"] = _normalize_pill_dict(raw_pill, merged.get("pill") or default_config()["pill"])

    if "refresh_sec" in patch:
        val = patch["refresh_sec"]
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError("'refresh_sec' must be numeric")
        fval = round(float(val), 1)
        if fval not in ALLOWED_REFRESH_SECS:
            raise ValueError(f"'refresh_sec' must be one of {ALLOWED_REFRESH_SECS}")
        merged["refresh_sec"] = fval

    if "timezones" in patch:
        tzs = patch["timezones"]
        if not isinstance(tzs, list) or not tzs:
            raise ValueError("'timezones' must be a non-empty list of IANA zones")
        if len(tzs) > 8:
            raise ValueError("Maximum 8 timezones allowed")
        cleaned: List[str] = []
        seen_tz: set = set()
        for item in tzs:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("Each timezone must be a non-empty string")
            tz_name = item.strip()
            try:
                ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError(f"Invalid IANA timezone: {tz_name}")
            if tz_name not in seen_tz:
                seen_tz.add(tz_name)
                cleaned.append(tz_name)
        merged["timezones"] = cleaned

    if "alerts" in patch:
        raw_alerts = patch["alerts"]
        if not isinstance(raw_alerts, dict):
            raise ValueError("'alerts' must be an object")
        alerts = dict(merged.get("alerts") or default_config()["alerts"])
        if "enabled" in raw_alerts:
            if not isinstance(raw_alerts["enabled"], bool):
                raise ValueError("'alerts.enabled' must be boolean")
            alerts["enabled"] = raw_alerts["enabled"]
        for key, lo, hi in (
            ("cpu_threshold", 10, 100),
            ("ram_threshold", 10, 100),
            ("battery_low", 5, 90),
        ):
            if key in raw_alerts:
                num = raw_alerts[key]
                if isinstance(num, bool) or not isinstance(num, (int, float)):
                    raise ValueError(f"'alerts.{key}' must be numeric")
                inum = int(round(num))
                if not (lo <= inum <= hi):
                    raise ValueError(f"'alerts.{key}' must be between {lo} and {hi}")
                alerts[key] = inum
        unknown_a = set(raw_alerts.keys()) - {"enabled", "cpu_threshold", "ram_threshold", "battery_low"}
        if unknown_a:
            raise ValueError(f"Unsupported alert field(s): {', '.join(sorted(unknown_a))}")
        merged["alerts"] = alerts

    return merged


def load_config(config_path: Path = CONFIG_FILE) -> Dict[str, Any]:
    """Load config from ~/.mac-stats/config.json, merging defaults defensively."""
    cfg = default_config()
    try:
        if config_path.exists():
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                tzs = raw.get("timezones")
                if isinstance(tzs, list) and tzs:
                    valid_tzs: List[str] = []
                    for t in tzs[:8]:
                        if isinstance(t, str) and t.strip():
                            try:
                                ZoneInfo(t.strip())
                                valid_tzs.append(t.strip())
                            except (ZoneInfoNotFoundError, ValueError):
                                continue
                    if valid_tzs:
                        cfg["timezones"] = valid_tzs
                pill = raw.get("pill")
                if isinstance(pill, dict):
                    cfg["pill"] = _normalize_pill_dict(pill, cfg["pill"])
                ref = raw.get("refresh_sec")
                if not isinstance(ref, bool) and isinstance(ref, (int, float)):
                    fref = round(float(ref), 1)
                    if fref in ALLOWED_REFRESH_SECS:
                        cfg["refresh_sec"] = fref
                alerts = raw.get("alerts")
                if isinstance(alerts, dict):
                    if isinstance(alerts.get("enabled"), bool):
                        cfg["alerts"]["enabled"] = alerts["enabled"]
                    for k, lo, hi in (("cpu_threshold", 10, 100), ("ram_threshold", 10, 100), ("battery_low", 5, 90)):
                        v = alerts.get(k)
                        if not isinstance(v, bool) and isinstance(v, (int, float)) and lo <= int(round(v)) <= hi:
                            cfg["alerts"][k] = int(round(v))
    except Exception:
        pass
    return cfg


def save_config(cfg: Dict[str, Any], config_path: Path = CONFIG_FILE) -> None:
    """Persist config atomically to ~/.mac-stats/config.json."""
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        tmp.replace(config_path)
    except OSError:
        pass


def detect_gpu_identity() -> Tuple[str, Optional[int]]:
    """Cache GPU model name and core count once at startup via SPDisplaysDataType."""
    raw = _run_cmd(["system_profiler", "SPDisplaysDataType", "-json"], timeout=4.0)
    if not raw:
        return "Apple GPU", None
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        displays = payload.get("SPDisplaysDataType") or []
        for entry in displays:
            if isinstance(entry, dict):
                model = entry.get("sppci_model") or entry.get("_name")
                cores_raw = entry.get("sppci_cores")
                cores = int(cores_raw) if cores_raw is not None and str(cores_raw).isdigit() else None
                if model:
                    return str(model), cores
    except Exception:
        pass
    return "Apple GPU", None


def collect_gpu(cached_name: Optional[str] = None, cached_cores: Optional[int] = None) -> Dict[str, Any]:
    """Collect Apple Silicon GPU utilization & memory via IOAccelerator, with fallback."""
    fallback_name = cached_name or "N/A"
    raw = _run_cmd(["ioreg", "-ar", "-d", "1", "-w", "0", "-c", "IOAccelerator"], timeout=2.0)
    if not raw or not raw.strip():
        return {
            "available": False,
            "name": fallback_name,
            "cores": cached_cores,
            "device_percent": None,
            "renderer_percent": None,
            "tiler_percent": None,
            "memory_used_bytes": None,
            "memory_alloc_bytes": None,
            "memory_used_mb": None,
            "memory_alloc_mb": None,
        }
    try:
        entries = plistlib.loads(raw)
    except Exception:
        entries = []

    if not isinstance(entries, list) or not entries:
        return {
            "available": False,
            "name": fallback_name,
            "cores": cached_cores,
            "device_percent": None,
            "renderer_percent": None,
            "tiler_percent": None,
            "memory_used_bytes": None,
            "memory_alloc_bytes": None,
            "memory_used_mb": None,
            "memory_alloc_mb": None,
        }

    # Prefer entry with PerformanceStatistics populated.
    chosen = entries[0]
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("PerformanceStatistics"), dict):
            chosen = entry
            break

    perf = chosen.get("PerformanceStatistics") or {}
    if not isinstance(perf, dict):
        perf = {}

    def _num(*keys: str) -> Optional[float]:
        for k in keys:
            val = perf.get(k)
            if isinstance(val, (int, float)):
                return float(val)
        return None

    device_pct = _num("Device Utilization %", "GPU Activity(%)", "GPU Core Utilization")
    renderer_pct = _num("Renderer Utilization %")
    tiler_pct = _num("Tiler Utilization %")

    used_bytes = _num("In use system memory", "vramUsedBytes", "gartUsedBytes")
    alloc_bytes = _num("Alloc system memory", "VRAM,totalMB")
    if alloc_bytes is not None and "VRAM,totalMB" in perf and "Alloc system memory" not in perf:
        alloc_bytes = alloc_bytes * 1024 * 1024

    gpu_name = cached_name or chosen.get("model") or chosen.get("IOClass") or "Apple GPU"
    if isinstance(gpu_name, bytes):
        gpu_name = gpu_name.decode("utf-8", errors="replace").rstrip("\x00")

    available = device_pct is not None or renderer_pct is not None or used_bytes is not None
    return {
        "available": available,
        "name": str(gpu_name),
        "cores": cached_cores,
        "device_percent": round(device_pct, 1) if device_pct is not None else None,
        "renderer_percent": round(renderer_pct, 1) if renderer_pct is not None else None,
        "tiler_percent": round(tiler_pct, 1) if tiler_pct is not None else None,
        "memory_used_bytes": int(used_bytes) if used_bytes is not None else None,
        "memory_alloc_bytes": int(alloc_bytes) if alloc_bytes is not None else None,
        "memory_used_mb": round(used_bytes / (1024 ** 2), 1) if used_bytes is not None else None,
        "memory_alloc_mb": round(alloc_bytes / (1024 ** 2), 1) if alloc_bytes is not None else None,
    }


def collect_fan_status() -> str:
    """Read fan status from IORegistry, reporting Fanless gracefully on MacBook Air."""
    raw = _run_cmd(["ioreg", "-r", "-c", "AppleSMC"], timeout=1.5)
    if raw:
        text = raw.decode("utf-8", errors="replace")
        match = re.search(r'"Fan\s*\d*"\s*=\s*(\d+)', text, re.IGNORECASE)
        if match:
            rpm = int(match.group(1))
            return f"{rpm} RPM" if rpm > 0 else "0 RPM (Idle)"
    return "Fanless"


def collect_thermal_and_assertions() -> Dict[str, Any]:
    """Read macOS thermal pressure state and active sleep assertions (caffeinate)."""
    thermal_level = 0
    thermal_label = "Nominal"
    try:
        import Foundation  # type: ignore

        state = int(Foundation.NSProcessInfo.processInfo().thermalState())
        if state in THERMAL_LABELS:
            thermal_level = state
            thermal_label = THERMAL_LABELS[state]
    except Exception:
        raw_therm = _run_cmd(["pmset", "-g", "therm"])
        if raw_therm:
            txt = raw_therm.decode("utf-8", errors="replace").lower()
            if "critical" in txt:
                thermal_level, thermal_label = 3, "Critical"
            elif "serious" in txt:
                thermal_level, thermal_label = 2, "Serious"

    raw_assert = _run_cmd(["pmset", "-g", "assertions"])
    prevent_idle = False
    caffeinate_active = False
    assertions: List[Dict[str, Any]] = []

    if raw_assert:
        text = raw_assert.decode("utf-8", errors="replace")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("PreventUserIdleSystemSleep") and stripped.endswith("1"):
                prevent_idle = True
            elif stripped.startswith("PreventSystemSleep") and not stripped.startswith("PreventSystemSleepSecurity") and stripped.endswith("1"):
                prevent_idle = True
            elif stripped.startswith("pid "):
                m = re.match(r"pid\s+(\d+)\(([^)]+)\):.*\b(NoIdleSleepAssertion|PreventUserIdleSystemSleep|PreventSystemSleep|PreventUserIdleDisplaySleep)\b", stripped)
                if m:
                    pid = int(m.group(1))
                    proc_name = m.group(2).strip()
                    a_type = m.group(3)
                    if proc_name.lower() == "caffeinate":
                        caffeinate_active = True
                    if a_type in ("NoIdleSleepAssertion", "PreventUserIdleSystemSleep", "PreventSystemSleep"):
                        prevent_idle = True
                    assertions.append({"pid": pid, "process": proc_name, "type": a_type})

    return {
        "thermal": thermal_label,
        "thermal_level": thermal_level,
        "fan": collect_fan_status(),
        "caffeinate_active": caffeinate_active,
        "prevent_idle_sleep": prevent_idle,
        "assertion_count": len(assertions),
        "assertions": assertions[:8],
    }


def _parse_bt_pct(val: Any) -> Optional[int]:
    """Parse Bluetooth battery percentage strings like '85%' or integer values."""
    if isinstance(val, (int, float)):
        pct = int(round(val))
        return pct if 0 <= pct <= 100 else None
    if isinstance(val, str):
        m = re.search(r"(\d+)", val)
        if m:
            pct = int(m.group(1))
            return pct if 0 <= pct <= 100 else None
    return None


def collect_bluetooth_devices() -> List[Dict[str, Any]]:
    """Collect connected Bluetooth devices & battery % without exposing MAC addresses."""
    devices_by_name: Dict[str, Dict[str, Any]] = {}

    raw_sp = _run_cmd(["system_profiler", "SPBluetoothDataType", "-json"], timeout=4.0)
    if raw_sp:
        try:
            payload = json.loads(raw_sp.decode("utf-8", errors="replace"))
            bt_list = payload.get("SPBluetoothDataType") or []
            for entry in bt_list:
                if not isinstance(entry, dict):
                    continue
                connected = entry.get("device_connected") or []
                if not isinstance(connected, list):
                    continue
                for item in connected:
                    if not isinstance(item, dict):
                        continue
                    for dev_name, props in item.items():
                        if not isinstance(props, dict):
                            continue
                        # Omit device_address (MAC address) strictly for privacy.
                        main_pct = _parse_bt_pct(
                            props.get("device_batteryLevelMain") or props.get("device_batteryPercent")
                        )
                        left_pct = _parse_bt_pct(props.get("device_batteryLevelLeft"))
                        right_pct = _parse_bt_pct(props.get("device_batteryLevelRight"))
                        case_pct = _parse_bt_pct(props.get("device_batteryLevelCase"))

                        details: Dict[str, int] = {}
                        if left_pct is not None:
                            details["left"] = left_pct
                        if right_pct is not None:
                            details["right"] = right_pct
                        if case_pct is not None:
                            details["case"] = case_pct

                        if main_pct is None and details:
                            sub_vals = [v for k, v in details.items() if k in ("left", "right")]
                            if sub_vals:
                                main_pct = min(sub_vals)

                        devices_by_name[dev_name] = {
                            "name": str(dev_name),
                            "type": str(props.get("device_minorType") or "Bluetooth"),
                            "battery_percent": main_pct,
                            "details": details,
                        }
        except Exception:
            pass
        finally:
            del raw_sp
            gc.collect()

    raw_io = _run_cmd(["ioreg", "-ar", "-k", "BatteryPercent"], timeout=2.0)
    if raw_io and raw_io.strip():
        try:
            io_entries = plistlib.loads(raw_io)
            if isinstance(io_entries, list):
                for entry in io_entries:
                    if not isinstance(entry, dict):
                        continue
                    name = entry.get("Product") or entry.get("DeviceName") or entry.get("Name")
                    pct = _parse_bt_pct(entry.get("BatteryPercent"))
                    if not name or pct is None:
                        continue
                    name_str = str(name)
                    details: Dict[str, int] = {}
                    for k_src, k_dst in (
                        ("BatteryPercentLeft", "left"),
                        ("BatteryPercentRight", "right"),
                        ("BatteryPercentCase", "case"),
                    ):
                        sub = _parse_bt_pct(entry.get(k_src))
                        if sub is not None:
                            details[k_dst] = sub
                    if name_str in devices_by_name:
                        if devices_by_name[name_str]["battery_percent"] is None:
                            devices_by_name[name_str]["battery_percent"] = pct
                        if details and not devices_by_name[name_str]["details"]:
                            devices_by_name[name_str]["details"] = details
                    else:
                        devices_by_name[name_str] = {
                            "name": name_str,
                            "type": str(entry.get("Transport") or "HID"),
                            "battery_percent": pct,
                            "details": details,
                        }
        except Exception:
            pass

    return list(devices_by_name.values())


def collect_world_clocks(timezones: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Format DST-accurate world clock entries via zoneinfo.ZoneInfo."""
    tz_list = timezones or DEFAULT_TIMEZONES
    clocks: List[Dict[str, str]] = []
    for tz_name in tz_list:
        try:
            zi = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            continue
        now = datetime.now(zi)
        city = tz_name.rsplit("/", 1)[-1].replace("_", " ")
        clocks.append(
            {
                "zone": tz_name,
                "label": city,
                "time_24": now.strftime("%H:%M"),
                "time_12": now.strftime("%I:%M %p").lstrip("0"),
                "date": now.strftime("%a %b %d"),
                "abbr": now.tzname() or tz_name,
                "offset": now.strftime("%z"),
            }
        )
    return clocks


def collect_uptime_seconds() -> int:
    """Return system uptime in seconds."""
    try:
        return max(0, int(time.time() - psutil.boot_time()))
    except Exception:
        return 0


class SingleInstanceGuard:
    """Enforce a single running mac-stats process via fcntl.flock()."""

    def __init__(self, lock_path: Path = LOCK_FILE) -> None:
        self.lock_path = lock_path
        self._fd: Optional[Any] = None

    def acquire(self) -> bool:
        """Acquire non-blocking exclusive lock; return False if already locked."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            fh.close()
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        self._fd = fh
        return True

    def release(self) -> None:
        """Release the lock file handle."""
        if self._fd is not None:
            try:
                fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._fd.close()
            except OSError:
                pass
            self._fd = None


class HistoryStore:
    """365-day SQLite WAL store tracking daily telemetry peaks."""

    def __init__(self, db_path: Path = HISTORY_DB, retention_days: int = HISTORY_RETENTION_DAYS) -> None:
        self.db_path = db_path
        self.retention_days = retention_days
        self._lock = threading.Lock()
        self._last_write_mono: float = 0.0
        self._cached_history: List[Dict[str, Any]] = []
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            try:
                conn = self._connect()
                try:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS daily_peaks (
                            date TEXT PRIMARY KEY,
                            peak_cpu REAL NOT NULL DEFAULT 0.0,
                            peak_gpu REAL NOT NULL DEFAULT 0.0,
                            peak_ram_pct REAL NOT NULL DEFAULT 0.0,
                            peak_swap_mb REAL NOT NULL DEFAULT 0.0,
                            battery_cycles INTEGER,
                            max_thermal TEXT NOT NULL DEFAULT 'Nominal',
                            updated_at TEXT NOT NULL
                        )
                        """
                    )
                    conn.commit()
                    self._cached_history = self._query_locked(conn)
                finally:
                    conn.close()
            except sqlite3.Error:
                self._cached_history = []

    def _query_locked(self, conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        cutoff = (datetime.now().date() - timedelta(days=self.retention_days - 1)).isoformat()
        rows = conn.execute(
            """
            SELECT date, peak_cpu, peak_gpu, peak_ram_pct, peak_swap_mb, battery_cycles, max_thermal, updated_at
            FROM daily_peaks
            WHERE date >= ?
            ORDER BY date ASC
            """,
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]

    def record_snapshot(self, snapshot: Dict[str, Any], force: bool = False) -> None:
        """Upsert today's daily peak metrics and prune records older than 365 days."""
        now_mono = time.monotonic()
        if not force and self._last_write_mono and (now_mono - self._last_write_mono) < 6.0:
            return

        today = datetime.now().strftime("%Y-%m-%d")
        now_iso = datetime.now().isoformat(timespec="seconds")
        cpu_pct = float((snapshot.get("cpu") or {}).get("total_percent") or 0.0)
        gpu_val = (snapshot.get("gpu") or {}).get("device_percent")
        gpu_pct = float(gpu_val) if gpu_val is not None else 0.0
        mem = snapshot.get("memory") or {}
        ram_pct = float(mem.get("used_percent") or 0.0)
        swap_mb = round(float(mem.get("swap_used") or 0.0) / (1024 ** 2), 1)
        cycles = (snapshot.get("battery") or {}).get("cycle_count")
        thermal = str((snapshot.get("sensors") or {}).get("thermal") or "Nominal")
        if thermal not in THERMAL_RANK:
            thermal = "Nominal"

        with self._lock:
            try:
                conn = self._connect()
                try:
                    existing = conn.execute(
                        "SELECT peak_cpu, peak_gpu, peak_ram_pct, peak_swap_mb, battery_cycles, max_thermal FROM daily_peaks WHERE date = ?",
                        (today,),
                    ).fetchone()
                    if existing:
                        new_cpu = max(float(existing["peak_cpu"]), cpu_pct)
                        new_gpu = max(float(existing["peak_gpu"]), gpu_pct)
                        new_ram = max(float(existing["peak_ram_pct"]), ram_pct)
                        new_swap = max(float(existing["peak_swap_mb"]), swap_mb)
                        new_cycles = cycles if cycles is not None else existing["battery_cycles"]
                        old_therm = str(existing["max_thermal"] or "Nominal")
                        new_therm = thermal if THERMAL_RANK.get(thermal, 0) >= THERMAL_RANK.get(old_therm, 0) else old_therm
                    else:
                        new_cpu, new_gpu, new_ram, new_swap = cpu_pct, gpu_pct, ram_pct, swap_mb
                        new_cycles, new_therm = cycles, thermal

                    conn.execute(
                        """
                        INSERT INTO daily_peaks (date, peak_cpu, peak_gpu, peak_ram_pct, peak_swap_mb, battery_cycles, max_thermal, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(date) DO UPDATE SET
                            peak_cpu = excluded.peak_cpu,
                            peak_gpu = excluded.peak_gpu,
                            peak_ram_pct = excluded.peak_ram_pct,
                            peak_swap_mb = excluded.peak_swap_mb,
                            battery_cycles = excluded.battery_cycles,
                            max_thermal = excluded.max_thermal,
                            updated_at = excluded.updated_at
                        """,
                        (today, round(new_cpu, 1), round(new_gpu, 1), round(new_ram, 1), round(new_swap, 1), new_cycles, new_therm, now_iso),
                    )
                    cutoff = (datetime.now().date() - timedelta(days=self.retention_days)).isoformat()
                    conn.execute("DELETE FROM daily_peaks WHERE date < ?", (cutoff,))
                    conn.commit()
                    self._cached_history = self._query_locked(conn)
                    self._last_write_mono = now_mono
                finally:
                    conn.close()
            except sqlite3.Error:
                pass

    def get_history(self, days: int = 365) -> List[Dict[str, Any]]:
        """Return cached daily peak records up to `days` days."""
        with self._lock:
            if days >= len(self._cached_history):
                return list(self._cached_history)
            return list(self._cached_history[-days:])


class AlertManager:
    """Evaluate threshold alerts with a 5-minute per-alert cooldown."""

    def __init__(self, cooldown_sec: float = ALERT_COOLDOWN_SEC) -> None:
        self.cooldown_sec = cooldown_sec
        self._last_fired: Dict[str, float] = {}

    def evaluate(
        self,
        snapshot: Dict[str, Any],
        config: Dict[str, Any],
        now_mono: Optional[float] = None,
    ) -> List[Tuple[str, str, str]]:
        """Return triggered (key, subtitle, message) alerts respecting cooldown."""
        alerts_cfg = (config or {}).get("alerts") or {}
        if not alerts_cfg.get("enabled", True):
            return []

        now = time.monotonic() if now_mono is None else now_mono
        fired: List[Tuple[str, str, str]] = []

        def _can_fire(key: str) -> bool:
            prev = self._last_fired.get(key)
            if prev is None or (now - prev) >= self.cooldown_sec:
                self._last_fired[key] = now
                return True
            return False

        cpu_pct = float((snapshot.get("cpu") or {}).get("total_percent") or 0.0)
        cpu_thresh = float(alerts_cfg.get("cpu_threshold", 85))
        if cpu_pct >= cpu_thresh and _can_fire("cpu_high"):
            fired.append(("cpu_high", "High CPU Usage", f"CPU reached {cpu_pct:.1f}% (threshold {cpu_thresh:.0f}%)."))

        mem = snapshot.get("memory") or {}
        ram_pct = float(mem.get("used_pct") if mem.get("used_pct") is not None else mem.get("used_percent") or 0.0)
        ram_thresh = float(alerts_cfg.get("ram_threshold", 85))
        if ram_pct >= ram_thresh and _can_fire("ram_high"):
            fired.append(("ram_high", "High Memory Usage", f"RAM reached {ram_pct:.1f}% (threshold {ram_thresh:.0f}%)."))

        batt = snapshot.get("battery") or {}
        batt_low = float(alerts_cfg.get("battery_low", 20))
        if (
            batt.get("has_battery")
            and not batt.get("plugged_in")
            and batt.get("percent") is not None
            and float(batt["percent"]) <= batt_low
            and _can_fire("battery_low")
        ):
            fired.append(("battery_low", "Low Battery", f"Battery at {float(batt['percent']):.0f}% (threshold {batt_low:.0f}%)."))

        return fired


class TelemetryCollector:
    """Multi-tier background daemon collecting fast (2s), medium (10s), and slow (60s) telemetry."""

    def __init__(
        self,
        interval: float = FAST_INTERVAL_SEC,
        medium_interval: float = MEDIUM_INTERVAL_SEC,
        slow_interval: float = SLOW_INTERVAL_SEC,
        history_store: Optional[HistoryStore] = None,
    ) -> None:
        self.interval = interval
        self.medium_interval = medium_interval
        self.slow_interval = slow_interval
        self.history = history_store or HistoryStore()
        self._lock = STATE_LOCK
        self._collect_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._medium_refresh_event = threading.Event()
        self._slow_refresh_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._medium_thread: Optional[threading.Thread] = None
        self._slow_thread: Optional[threading.Thread] = None
        self._snapshot: Dict[str, Any] = STATE
        self._config: Dict[str, Any] = load_config()
        self._gpu_name, self._gpu_cores = detect_gpu_identity()
        self._medium_data: Dict[str, Any] = {
            "gpu": {
                "available": False,
                "name": self._gpu_name,
                "cores": self._gpu_cores,
                "device_percent": None,
                "renderer_percent": None,
                "tiler_percent": None,
                "memory_used_bytes": None,
                "memory_alloc_bytes": None,
                "memory_used_mb": None,
                "memory_alloc_mb": None,
            },
            "battery": {},
            "sensors": {
                "thermal": "Nominal",
                "thermal_level": 0,
                "caffeinate_active": False,
                "prevent_idle_sleep": False,
                "assertion_count": 0,
                "assertions": [],
            },
            "processes": {"by_cpu": [], "by_ram": [], "process_count": 0, "thread_count": 0},
        }
        self._slow_data: Dict[str, Any] = {
            "volumes": [],
            "smart_status": "Unknown",
            "ports": [],
            "bluetooth": [],
            "clocks": collect_world_clocks(self._config.get("timezones")),
        }

        self._last_io_mono: Optional[float] = None
        self._last_disk_rw: Optional[Tuple[int, int]] = None
        self._last_disk_iops: Optional[Tuple[int, int]] = None
        self._disk_session_base: Optional[Tuple[int, int]] = None
        self._last_net_io: Optional[Tuple[int, int]] = None
        self._last_swap_io: Optional[Tuple[int, int]] = None
        self._net_session_base: Optional[Tuple[int, int]] = None
        self._peak_rx_kb_s: float = 0.0
        self._peak_tx_kb_s: float = 0.0
        self._roll_buffers: Dict[str, deque] = {
            "battery_pct": deque(maxlen=24),
            "ram_pct": deque(maxlen=24),
            "net_down_kbs": deque(maxlen=24),
            "gpu_pct": deque(maxlen=24),
        }

    def _prime_counters(self) -> None:
        """Prime psutil interval-less CPU counters and I/O baselines on worker thread."""
        psutil.cpu_times_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)
        for _ in psutil.process_iter(attrs=["pid", "cpu_percent"]):
            pass
        disk_raw = collect_disk_raw()
        net_raw = collect_network_raw()
        swap = psutil.swap_memory()
        self._last_io_mono = time.monotonic()
        self._last_disk_rw = (disk_raw["read_bytes"], disk_raw["write_bytes"])
        self._last_disk_iops = (disk_raw["read_count"], disk_raw["write_count"])
        self._disk_session_base = self._last_disk_rw
        self._last_net_io = (net_raw["bytes_sent"], net_raw["bytes_recv"])
        self._last_swap_io = (int(swap.sin), int(swap.sout))
        self._net_session_base = self._last_net_io

    def _compute_fast_io_and_memory(self) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], bool]:
        """Compute disk, network, and swap I/O rates with sleep/wake spike guard."""
        now_mono = time.monotonic()
        disk_raw = collect_disk_raw()
        net_raw = collect_network_raw()
        mem_data = collect_memory()

        curr_disk = (disk_raw["read_bytes"], disk_raw["write_bytes"])
        curr_iops = (disk_raw["read_count"], disk_raw["write_count"])
        curr_net = (net_raw["bytes_sent"], net_raw["bytes_recv"])
        curr_swap = (mem_data["swap_sin_bytes"], mem_data["swap_sout_bytes"])
        if self._net_session_base is None:
            self._net_session_base = curr_net
        if self._disk_session_base is None:
            self._disk_session_base = curr_disk

        spike_guarded = False
        read_mb_s = 0.0
        write_mb_s = 0.0
        read_iops = 0.0
        write_iops = 0.0
        tx_kb_s = 0.0
        rx_kb_s = 0.0
        swap_in_mb_s = 0.0
        swap_out_mb_s = 0.0

        if self._last_io_mono is not None and self._last_disk_rw is not None and self._last_net_io is not None:
            raw_dt = now_mono - self._last_io_mono
            if raw_dt > SPIKE_GUARD_MAX_DT_SEC:
                # Discard rate samples across sleep/wake gaps to prevent false I/O spikes.
                spike_guarded = True
            else:
                dt = max(raw_dt, MIN_DT_SEC)
                d_read = max(0, curr_disk[0] - self._last_disk_rw[0])
                d_write = max(0, curr_disk[1] - self._last_disk_rw[1])
                d_tx = max(0, curr_net[0] - self._last_net_io[0])
                d_rx = max(0, curr_net[1] - self._last_net_io[1])

                read_mb_s = round((d_read / dt) / (1024 ** 2), 2)
                write_mb_s = round((d_write / dt) / (1024 ** 2), 2)
                tx_kb_s = round((d_tx / dt) / 1024.0, 1)
                rx_kb_s = round((d_rx / dt) / 1024.0, 1)

                if self._last_disk_iops is not None:
                    d_riops = max(0, curr_iops[0] - self._last_disk_iops[0])
                    d_wiops = max(0, curr_iops[1] - self._last_disk_iops[1])
                    read_iops = round(d_riops / dt, 1)
                    write_iops = round(d_wiops / dt, 1)

                if self._last_swap_io is not None:
                    d_sin = max(0, curr_swap[0] - self._last_swap_io[0])
                    d_sout = max(0, curr_swap[1] - self._last_swap_io[1])
                    swap_in_mb_s = round((d_sin / dt) / (1024 ** 2), 2)
                    swap_out_mb_s = round((d_sout / dt) / (1024 ** 2), 2)

                self._peak_rx_kb_s = max(self._peak_rx_kb_s, rx_kb_s)
                self._peak_tx_kb_s = max(self._peak_tx_kb_s, tx_kb_s)

        self._last_io_mono = now_mono
        self._last_disk_rw = curr_disk
        self._last_disk_iops = curr_iops
        self._last_net_io = curr_net
        self._last_swap_io = curr_swap

        mem_data["swap_in_mb_s"] = swap_in_mb_s
        mem_data["swap_out_mb_s"] = swap_out_mb_s

        disk_out = {
            **disk_raw,
            "read_mb_s": read_mb_s,
            "write_mb_s": write_mb_s,
            "read_iops": read_iops,
            "write_iops": write_iops,
            "session_read_bytes": max(0, curr_disk[0] - self._disk_session_base[0]),
            "session_write_bytes": max(0, curr_disk[1] - self._disk_session_base[1]),
        }
        session_tx = max(0, curr_net[0] - self._net_session_base[0])
        session_rx = max(0, curr_net[1] - self._net_session_base[1])
        net_out = {
            "primary_interface": net_raw["primary_interface"],
            "lan_ip": net_raw["lan_ip"],
            "lan_ipv6": net_raw["lan_ipv6"],
            "interfaces": net_raw["interfaces"],
            "vpn_active": net_raw["vpn_active"],
            "vpn_interfaces": net_raw["vpn_interfaces"],
            "tx_kb_s": tx_kb_s,
            "rx_kb_s": rx_kb_s,
            "tx_mb_s": round(tx_kb_s / 1024.0, 2),
            "rx_mb_s": round(rx_kb_s / 1024.0, 2),
            "peak_rx_kb_s": round(self._peak_rx_kb_s, 1),
            "peak_tx_kb_s": round(self._peak_tx_kb_s, 1),
            "session_tx_bytes": session_tx,
            "session_rx_bytes": session_rx,
        }
        return mem_data, disk_out, net_out, spike_guarded

    def collect_medium_once(self) -> Dict[str, Any]:
        """Run medium (5s) collectors: GPU, battery, thermal/fan/connections, top 8 procs."""
        procs = collect_top_processes(limit=8)
        conns = collect_connection_counts()
        gpu_data = collect_gpu(self._gpu_name, self._gpu_cores)
        batt_data = collect_battery()
        medium_payload = {
            "gpu": gpu_data,
            "battery": batt_data,
            "sensors": collect_thermal_and_assertions(),
            "connections": conns,
            "processes": {"by_cpu": procs["by_cpu"], "by_ram": procs["by_ram"]},
            "_proc_counts": (procs["process_count"], procs["thread_count"]),
            "medium_updated_at": time.time(),
        }
        with STATE_LOCK:
            self._roll_buffers["battery_pct"].append(float(batt_data.get("percent") or 0.0))
            self._roll_buffers["gpu_pct"].append(float(gpu_data.get("device_percent") or 0.0))
            self._medium_data = medium_payload
            if STATE:
                merged = {k: v for k, v in medium_payload.items() if k != "_proc_counts"}
                STATE.update(merged)
                STATE["roll_history"] = {k: list(v) for k, v in self._roll_buffers.items()}
        return medium_payload

    def collect_slow_once(self) -> Dict[str, Any]:
        """Run slow (60s) collectors: disk volumes/SMART, listening ports, Bluetooth, clocks."""
        cfg = load_config()
        smart_status = collect_disk_smart()
        volumes = collect_disk_volumes(root_smart=smart_status)
        ports = collect_listening_ports()
        bluetooth = collect_bluetooth_devices()
        clocks = collect_world_clocks(cfg.get("timezones"))
        slow_payload = {
            "smart_status": smart_status,
            "volumes": volumes,
            "ports": ports,
            "bluetooth": bluetooth,
            "clocks": clocks,
            "slow_updated_at": time.time(),
        }
        with STATE_LOCK:
            self._config = cfg
            self._slow_data = slow_payload
            if STATE:
                STATE.update(slow_payload)
        return slow_payload

    def trigger_slow_refresh(self) -> None:
        """Wake medium and slow worker threads immediately for on-demand refresh."""
        self._medium_refresh_event.set()
        self._slow_refresh_event.set()

    def collect_once(self) -> Dict[str, Any]:
        """Collect one complete fast telemetry snapshot and publish to shared STATE."""
        with self._collect_lock:
            with STATE_LOCK:
                has_batt = bool((self._medium_data.get("battery") or {}))
            if not has_batt:
                self.collect_medium_once()
            mem_data, disk_data, net_data, spike_guarded = self._compute_fast_io_and_memory()
            with STATE_LOCK:
                medium_copy = dict(self._medium_data)
                slow_copy = dict(self._slow_data)
                tzs = list(self._config.get("timezones") or DEFAULT_TIMEZONES)
            proc_counts = medium_copy.pop("_proc_counts", None)
            slow_copy["clocks"] = collect_world_clocks(tzs)
            cpu_data = collect_cpu(proc_counts=proc_counts)
            with STATE_LOCK:
                self._roll_buffers["ram_pct"].append(float(mem_data.get("used_pct") or 0.0))
                self._roll_buffers["net_down_kbs"].append(float(net_data.get("rx_kb_s") or 0.0))
                roll_history = {k: list(v) for k, v in self._roll_buffers.items()}
            snapshot = {
                "app": APP_NAME,
                "version": APP_VERSION,
                "meta": {
                    "name": APP_NAME,
                    "version": APP_VERSION,
                    "vendor": APP_VENDOR,
                    "vendor_url": APP_VENDOR_URL,
                },
                "timestamp": time.time(),
                "uptime_seconds": cpu_data["uptime_seconds"],
                "spike_guarded": spike_guarded,
                "config": self.get_config(),
                "roll_history": roll_history,
                "cpu": cpu_data,
                "memory": mem_data,
                "disk": disk_data,
                "network": net_data,
                **medium_copy,
                **slow_copy,
            }
            self.history.record_snapshot(snapshot)
            snapshot["history"] = self.history.get_history(HISTORY_RETENTION_DAYS)
            with STATE_LOCK:
                STATE.clear()
                STATE.update(snapshot)
            self._ready_event.set()
            return snapshot

    def get_config(self) -> Dict[str, Any]:
        """Return a shallow copy of the current runtime configuration."""
        with STATE_LOCK:
            return json.loads(json.dumps(self._config))

    def update_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """Validate, merge, persist config.json, and update live STATE immediately."""
        with STATE_LOCK:
            updated = validate_and_merge_config(self._config, patch)
            self._config = updated
            clocks = collect_world_clocks(updated.get("timezones"))
            self._slow_data["clocks"] = clocks
            if STATE:
                STATE["config"] = json.loads(json.dumps(updated))
                STATE["clocks"] = clocks
        save_config(updated)
        return updated

    def update_pill_config(self, key: str, enabled: bool) -> Dict[str, Any]:
        """Update a Menu Bar Pill toggle and persist config.json."""
        norm_key = "bat" if key == "battery" else key
        return self.update_config({"pill": {norm_key: bool(enabled)}})

    def wait_ready(self, timeout: float = 2.0) -> bool:
        """Wait for the first background sample to finish."""
        return self._ready_event.wait(timeout=timeout)

    def get_snapshot(self) -> Dict[str, Any]:
        """Return the latest collected telemetry snapshot from shared STATE."""
        with STATE_LOCK:
            if STATE:
                return dict(STATE)
        return self.collect_once()

    def _run_loop(self) -> None:
        """Poll fast telemetry in a non-blocking 2s loop until stopped."""
        # Prime on the collector thread because psutil stores CPU baselines per-thread.
        self._prime_counters()
        if not self._stop_event.wait(0.5):
            try:
                self.collect_once()
            except Exception:
                pass
        while not self._stop_event.wait(self.interval):
            try:
                self.collect_once()
            except Exception:
                # Keep collector alive even if a transient OS query fails.
                continue

    def _run_medium_loop(self) -> None:
        """Poll medium telemetry (GPU, battery, sensors, top 8 procs) every 5s or on refresh."""
        for _ in psutil.process_iter(attrs=["pid", "cpu_percent"]):
            pass
        if not self._stop_event.wait(0.4):
            try:
                self.collect_medium_once()
            except Exception:
                pass
        while not self._stop_event.is_set():
            self._medium_refresh_event.wait(timeout=self.medium_interval)
            self._medium_refresh_event.clear()
            if self._stop_event.is_set():
                break
            try:
                self.collect_medium_once()
            except Exception:
                continue

    def _run_slow_loop(self) -> None:
        """Poll slow telemetry every 60s or immediately on manual refresh."""
        try:
            self.collect_slow_once()
        except Exception:
            pass
        while not self._stop_event.is_set():
            triggered = self._slow_refresh_event.wait(timeout=self.slow_interval)
            self._slow_refresh_event.clear()
            if self._stop_event.is_set():
                break
            try:
                self.collect_slow_once()
                if triggered:
                    self.collect_once()
            except Exception:
                continue

    def start(self) -> None:
        """Start background telemetry collector threads."""
        self._stop_event.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run_loop, name="mac-stats-fast", daemon=True)
            self._thread.start()
        if self._medium_thread is None or not self._medium_thread.is_alive():
            self._medium_thread = threading.Thread(target=self._run_medium_loop, name="mac-stats-medium", daemon=True)
            self._medium_thread.start()
        if self._slow_thread is None or not self._slow_thread.is_alive():
            self._slow_thread = threading.Thread(target=self._run_slow_loop, name="mac-stats-slow", daemon=True)
            self._slow_thread.start()

    def stop(self) -> None:
        """Signal collector threads to stop and wait briefly."""
        self._stop_event.set()
        self._medium_refresh_event.set()
        self._slow_refresh_event.set()
        for thr in (self._thread, self._medium_thread, self._slow_thread):
            if thr is not None and thr.is_alive():
                thr.join(timeout=1.0)


def _fmt_gb(num_bytes: int) -> str:
    """Format byte count in gigabytes with one decimal place."""
    return f"{num_bytes / (1024 ** 3):.1f}G"


def _fmt_mem_compact(num_bytes: int) -> str:
    """Format process RSS compactly as M or G."""
    mb = num_bytes / (1024 ** 2)
    if mb >= 1024:
        return f"{mb / 1024:.1f}G"
    return f"{mb:.0f}M"


DASHBOARD_HTML = """<!doctype html>
<html lang="en" data-theme="light">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>mac-stats · by iMono</title>
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%231d1d1f'/%3E%3Cpath d='M16 5L27 16L16 27L5 16Z' fill='none' stroke='%23f5f5f7' stroke-width='2'/%3E%3Cpath d='M16 10.5L21.5 16L16 21.5L10.5 16Z' fill='%23f5f5f7'/%3E%3C/svg%3E">
  <script>
    (function () {
      try {
        var saved = localStorage.getItem("mac-stats-theme");
        var preferDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
        document.documentElement.setAttribute("data-theme", saved || (preferDark ? "dark" : "light"));
      } catch (e) {}
    })();
  </script>
  <style>
    :root,
    html[data-theme="light"] {
      --bg: #FBFBFD;
      --card: #FFFFFF;
      --inner: #F5F5F7;
      --glass: rgba(251, 251, 253, 0.82);
      --border: rgba(0, 0, 0, 0.08);
      --border-strong: rgba(0, 0, 0, 0.16);
      --shadow: 0 1px 2px rgba(0, 0, 0, 0.04);
      --text: #1D1D1F;
      --muted: #6E6E73;
      --dim: #8E8E93;
      --cyan: #007AFF;
      --green: #34C759;
      --amber: #FF9500;
      --crimson: #FF3B30;
      --violet: #5856D6;
      --track: rgba(0, 0, 0, 0.06);
      --seg-bg: rgba(0, 0, 0, 0.05);
      --seg-active: #FFFFFF;
    }
    html[data-theme="dark"] {
      --bg: #0B0B0D;
      --card: #141417;
      --inner: #0B0B0D;
      --glass: rgba(11, 11, 13, 0.82);
      --border: rgba(255, 255, 255, 0.08);
      --border-strong: rgba(255, 255, 255, 0.18);
      --shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
      --text: #F5F5F7;
      --muted: #A1A1A6;
      --dim: #7C7C82;
      --cyan: #007AFF;
      --green: #34C759;
      --amber: #FF9500;
      --crimson: #FF3B30;
      --violet: #5E5CE6;
      --track: rgba(255, 255, 255, 0.08);
      --seg-bg: rgba(255, 255, 255, 0.08);
      --seg-active: #2C2C30;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    html { scroll-behavior: smooth; }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", sans-serif;
      font-size: 13px;
      line-height: 1.45;
      font-variant-numeric: tabular-nums;
      -webkit-font-smoothing: antialiased;
    }
    .mono {
      font-family: "SF Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, monospace;
      font-variant-numeric: tabular-nums;
    }
    .nav-wrap {
      position: sticky;
      top: 0;
      z-index: 40;
      background: var(--glass);
      -webkit-backdrop-filter: saturate(180%) blur(20px);
      backdrop-filter: saturate(180%) blur(20px);
      border-bottom: 1px solid var(--border);
    }
    .topbar {
      max-width: 1200px;
      margin: 0 auto;
      padding: 10px 18px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 8px;
      font-weight: 600;
      font-size: 14px;
      letter-spacing: -0.015em;
    }
    .nav-links {
      display: flex;
      align-items: center;
      gap: 16px;
      font-size: 12.5px;
      font-weight: 500;
    }
    .nav-links a {
      color: var(--muted);
      text-decoration: none;
    }
    .nav-links a:hover { color: var(--text); }
    @media (max-width: 820px) { .nav-links { display: none; } }
    .shell {
      max-width: 1200px;
      margin: 0 auto;
      padding: 16px 18px 28px 18px;
    }
    .status-strip {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 14px;
    }
    .kpi-strip {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 14px;
      scroll-margin-top: 70px;
    }
    @media (max-width: 900px) { .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
    @media (max-width: 520px) { .kpi-strip { grid-template-columns: 1fr; } }
    .sum-card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 13px 15px;
      box-shadow: var(--shadow);
    }
    .sum-lbl { font-size: 11px; font-weight: 600; color: var(--muted); margin-bottom: 4px; }
    .sum-val { font-size: 22px; font-weight: 700; letter-spacing: -0.025em; line-height: 1.15; }
    .sum-sub { font-size: 11px; color: var(--dim); margin-top: 3px; }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      border: 1px solid var(--border);
      background: var(--card);
      border-radius: 980px;
      padding: 3px 9px;
      font-size: 11px;
      font-weight: 600;
      color: var(--muted);
    }
    .pill-ok { color: var(--green); border-color: rgba(52, 199, 89, 0.35); }
    .pill-amber { color: var(--amber); border-color: rgba(255, 149, 0, 0.35); }
    .pill-crimson { color: var(--crimson); border-color: rgba(255, 59, 48, 0.35); }
    .dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
    .top-actions {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 7px;
      font-size: 11px;
      color: var(--muted);
    }
    .btn {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 980px;
      padding: 4px 11px;
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn:hover { border-color: var(--border-strong); }
    .btn.active { background: var(--cyan); color: #FFFFFF; border-color: var(--cyan); }
    .input {
      background: var(--inner);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 5px 9px;
      font-size: 11.5px;
    }
    .settings-drawer {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 14px 16px;
      margin-bottom: 14px;
      box-shadow: var(--shadow);
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 12px;
      align-items: center;
    }
    .settings-drawer.hidden { display: none; }
    .set-group { grid-column: span 4; display: flex; flex-direction: column; gap: 6px; }
    @media (max-width: 960px) { .set-group { grid-column: span 12; } }
    .set-label { font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--dim); font-weight: 600; }
    .set-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 14px;
    }
    @media (max-width: 860px) { .grid { grid-template-columns: 1fr; } }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 16px;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
      scroll-margin-top: 68px;
      min-width: 0;
    }
    .card:target { border-color: var(--cyan); }
    .col-3, .col-4, .col-6 { grid-column: span 1; }
    .col-12 { grid-column: span 2; }
    @media (max-width: 860px) { .col-12 { grid-column: span 1; } }
    .card-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 10px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border);
    }
    .card-title { font-size: 13px; font-weight: 600; letter-spacing: -0.01em; color: var(--text); }
    .card-sub { font-size: 11px; color: var(--dim); }
    .kpi { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 9px; }
    .kpi-value { font-size: 24px; font-weight: 700; letter-spacing: -0.03em; line-height: 1.1; }
    .kpi-meta { font-size: 11px; color: var(--muted); text-align: right; }
    .spark-wrap {
      width: 100%;
      height: 44px;
      background: var(--inner);
      border: 1px solid var(--border);
      border-radius: 10px;
      margin-bottom: 10px;
      overflow: hidden;
    }
    .spark-svg { display: block; width: 100%; height: 100%; }
    .bar-track {
      width: 100%;
      height: 7px;
      background: var(--track);
      border-radius: 980px;
      overflow: hidden;
      display: flex;
      margin-bottom: 10px;
    }
    .seg { height: 100%; transition: width 160ms linear; }
    .seg-user { background: var(--cyan); }
    .seg-sys { background: var(--amber); }
    .seg-used { background: var(--cyan); }
    .seg-comp { background: var(--violet); }
    .seg-swap { background: var(--crimson); }
    .seg-batt { background: var(--green); }
    .kv-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 8px; }
    .kv {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 5px;
      padding: 6px 9px;
      background: var(--inner);
      border: 1px solid var(--border);
      border-radius: 10px;
    }
    .kv-label { display: inline-flex; align-items: center; gap: 5px; color: var(--muted); font-size: 11px; white-space: nowrap; }
    .swatch { width: 6px; height: 6px; border-radius: 50%; display: inline-block; flex-shrink: 0; }
    .kv-val { font-size: 11px; font-weight: 600; color: var(--text); text-align: right; }
    .core-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(56px, 1fr)); gap: 5px; margin-top: 10px; }
    .core-cell { background: var(--inner); border: 1px solid var(--border); border-radius: 8px; padding: 5px 6px; }
    .core-head { display: flex; justify-content: space-between; font-size: 10px; color: var(--muted); margin-bottom: 3px; }
    .core-bar { height: 3px; background: var(--track); border-radius: 980px; overflow: hidden; }
    .core-fill { height: 100%; background: var(--cyan); }
    .sub-block { margin-top: 9px; padding-top: 8px; border-top: 1px solid var(--border); }
    .sub-head { display: flex; justify-content: space-between; font-size: 11px; color: var(--muted); margin-bottom: 4px; }
    .vol-list, .bt-list, .clock-list { display: flex; flex-direction: column; gap: 7px; }
    .vol-item, .bt-item, .clock-item {
      background: var(--inner);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px 10px;
    }
    .vol-top, .bt-top { display: flex; justify-content: space-between; align-items: center; font-size: 11px; margin-bottom: 5px; }
    .bt-sub { font-size: 11px; color: var(--dim); margin-top: 3px; }
    .clock-item { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .clock-city { font-weight: 600; font-size: 12px; }
    .clock-meta { font-size: 11px; color: var(--dim); }
    .clock-right { display: flex; align-items: center; gap: 8px; }
    .clock-time { font-size: 14px; font-weight: 600; color: var(--text); }
    .clock-form { display: flex; gap: 6px; margin-top: 9px; padding-top: 8px; border-top: 1px solid var(--border); }
    .clock-err { font-size: 11px; color: var(--crimson); margin-top: 4px; }
    .controls {
      display: inline-flex;
      align-items: center;
      gap: 2px;
      flex-wrap: wrap;
      background: var(--seg-bg);
      padding: 3px;
      border-radius: 980px;
    }
    .controls .btn { border: none; background: transparent; color: var(--muted); padding: 3px 9px; }
    .controls .btn.active { background: var(--seg-active); color: var(--text); }
    .hist-chart {
      display: flex;
      align-items: flex-end;
      gap: 4px;
      height: 110px;
      padding: 10px 10px 6px 10px;
      background: var(--inner);
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow-x: auto;
    }
    .hist-bar-col {
      flex: 1 1 8px;
      min-width: 6px;
      max-width: 26px;
      height: 100%;
      display: flex;
      flex-direction: column;
      justify-content: flex-end;
      align-items: center;
      gap: 4px;
    }
    .hist-bar { width: 100%; min-height: 2px; background: var(--cyan); border-radius: 3px 3px 0 0; }
    .hist-bar.amber { background: var(--amber); }
    .hist-bar.crimson { background: var(--crimson); }
    .hist-lbl { font-size: 9px; color: var(--dim); white-space: nowrap; }
    .hist-summary { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 9px; font-size: 11px; color: var(--muted); }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); }
    th { font-size: 10.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--dim); }
    td.num, th.num { text-align: right; }
    tbody tr:last-child td { border-bottom: none; }
    .truncate { max-width: 230px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .empty-msg {
      color: var(--dim);
      font-size: 12px;
      padding: 9px 11px;
      background: var(--inner);
      border: 1px solid var(--border);
      border-radius: 10px;
    }
    .brand-vendor {
      font-size: 11px;
      color: var(--muted);
      background: var(--inner);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 1px 6px;
      text-decoration: none;
    }
    .brand-vendor:hover { color: var(--text); }
    .footer {
      margin-top: 18px;
      padding-top: 14px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      justify-content: space-between;
      align-items: center;
      font-size: 11.5px;
      color: var(--muted);
    }
    .footer a { color: var(--text); font-weight: 500; text-decoration: none; }
    .footer a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <div class="nav-wrap">
    <header class="topbar">
      <div class="brand">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 2L22 12L12 22L2 12Z"></path>
          <path d="M6 12H9L11 8.5L13 15.5L15 12H18"></path>
        </svg>
        <span>mac-stats</span>
        <a class="brand-vendor" href="https://imono.pro.bd" target="_blank" rel="noopener noreferrer">by iMono</a>
        <span class="pill mono" id="app-version">v1.1.0</span>
      </div>
      <nav class="nav-links" aria-label="Dashboard sections">
        <a href="#overview">Overview</a>
        <a href="#battery">Power</a>
        <a href="#ram">Memory</a>
        <a href="#network">Network</a>
        <a href="#history">History</a>
      </nav>
      <div class="top-actions">
        <span class="pill mono pill-ok" id="conn-pill"><span class="dot"></span><span id="host-badge">127.0.0.1:4598</span> · <span id="conn-label">LIVE 1.5s</span></span>
        <button type="button" class="btn" id="theme-toggle" aria-label="Toggle Light and Dark mode"></button>
        <button type="button" class="btn" id="btn-refresh">Refresh</button>
        <button type="button" class="btn" id="btn-settings">Settings</button>
      </div>
    </header>
  </div>
  <div class="shell">
    <div class="status-strip">
      <div class="top-actions">
        <span class="pill mono pill-ok" id="thermal-pill">THERMAL: NOMINAL</span>
        <span class="pill mono" id="fan-pill">FAN: --</span>
        <span class="pill mono" id="caff-pill">CAFFEINATE: OFF</span>
      </div>
      <span class="mono" style="font-size:11px;color:var(--muted)" id="updated-at">--:--:--</span>
    </div>

    <section class="kpi-strip" id="overview">
      <div class="sum-card">
        <div class="sum-lbl">CPU Load</div>
        <div class="sum-val mono" id="sum-cpu">--%</div>
        <div class="sum-sub mono" id="sum-cpu-sub">Load --</div>
      </div>
      <div class="sum-card">
        <div class="sum-lbl">Signed Power Flow</div>
        <div class="sum-val mono" id="sum-batt">--%</div>
        <div class="sum-sub mono" id="sum-batt-sub">--</div>
      </div>
      <div class="sum-card">
        <div class="sum-lbl">Memory (vm_stat)</div>
        <div class="sum-val mono" id="sum-ram">--G</div>
        <div class="sum-sub mono" id="sum-ram-sub">--% used</div>
      </div>
      <div class="sum-card">
        <div class="sum-lbl">Active Network (en0)</div>
        <div class="sum-val mono" id="sum-net">-- KB/s</div>
        <div class="sum-sub mono" id="sum-net-sub">↑ -- KB/s</div>
      </div>
    </section>

    <section class="settings-drawer hidden" id="settings-drawer">
      <div class="set-group">
        <span class="set-label">Menu Bar Pill Modules</span>
        <div class="set-row" id="pill-cfg-row">
          <button type="button" class="btn mono" data-pill="cpu">CPU</button>
          <button type="button" class="btn mono" data-pill="gpu">GPU</button>
          <button type="button" class="btn mono" data-pill="ram">RAM</button>
          <button type="button" class="btn mono" data-pill="net">Net</button>
          <button type="button" class="btn mono" data-pill="bat">Battery</button>
          <button type="button" class="btn mono" data-pill="clock">Clock</button>
        </div>
      </div>
      <div class="set-group">
        <span class="set-label">Refresh Cadence</span>
        <div class="set-row" id="refresh-cfg-row">
          <button type="button" class="btn mono" data-sec="1.5">1.5s</button>
          <button type="button" class="btn mono" data-sec="2.0">2s</button>
          <button type="button" class="btn mono" data-sec="3.0">3s</button>
          <button type="button" class="btn mono" data-sec="5.0">5s</button>
        </div>
      </div>
      <div class="set-group">
        <span class="set-label">Alert Thresholds (5m Cooldown)</span>
        <div class="set-row">
          <button type="button" class="btn mono" id="btn-alerts-enable">Alerts: ON</button>
          <input type="number" class="input mono" id="inp-cpu-th" min="10" max="100" style="width:54px" title="CPU % threshold">
          <input type="number" class="input mono" id="inp-ram-th" min="10" max="100" style="width:54px" title="RAM % threshold">
          <input type="number" class="input mono" id="inp-bat-th" min="5" max="90" style="width:54px" title="Battery low % threshold">
          <button type="button" class="btn mono" id="btn-save-alerts">Apply</button>
        </div>
        <div class="clock-err mono" id="cfg-status"></div>
      </div>
    </section>

    <main class="grid">
      <section class="card col-3">
        <div class="card-head">
          <span class="card-title">CPU</span>
          <span class="card-sub mono" id="cpu-cores">--</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="cpu-total">--%</div>
          <div class="kpi-meta mono" id="cpu-load">Load --</div>
        </div>
        <div class="spark-wrap"><svg class="spark-svg" id="spark-cpu" viewBox="0 0 240 44" preserveAspectRatio="none"></svg></div>
        <div class="bar-track" aria-label="CPU user/system split">
          <div class="seg seg-user" id="bar-cpu-user" style="width:0%"></div>
          <div class="seg seg-sys" id="bar-cpu-sys" style="width:0%"></div>
        </div>
        <div class="kv-list">
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--cyan)"></span>User / Sys</span>
            <span class="kv-val mono" id="cpu-us">-- / --</span>
          </div>
          <div class="kv">
            <span class="kv-label">Idle</span>
            <span class="kv-val mono" id="cpu-idle">--%</span>
          </div>
          <div class="kv">
            <span class="kv-label">Uptime</span>
            <span class="kv-val mono" id="cpu-uptime">--</span>
          </div>
          <div class="kv">
            <span class="kv-label">Procs / Thr</span>
            <span class="kv-val mono" id="cpu-pt">-- / --</span>
          </div>
        </div>
        <div class="core-grid" id="core-grid"></div>
      </section>

      <section class="card col-3" id="gpu">
        <div class="card-head">
          <span class="card-title">GPU</span>
          <span class="card-sub mono truncate" id="gpu-name">--</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="gpu-pct">--%</div>
          <div class="kpi-meta mono" id="gpu-mem">--M in use</div>
        </div>
        <div class="spark-wrap"><svg class="spark-svg" id="spark-gpu" viewBox="0 0 240 44" preserveAspectRatio="none"></svg></div>
        <div class="bar-track"><div class="seg seg-used" id="bar-gpu" style="width:0%"></div></div>
        <div class="kv-list">
          <div class="kv"><span class="kv-label">Renderer</span><span class="kv-val mono" id="gpu-ren">--%</span></div>
          <div class="kv"><span class="kv-label">Tiler</span><span class="kv-val mono" id="gpu-til">--%</span></div>
          <div class="kv"><span class="kv-label">VRAM Used</span><span class="kv-val mono" id="gpu-used-mb">--M</span></div>
          <div class="kv"><span class="kv-label">VRAM Pool</span><span class="kv-val mono" id="gpu-alloc-mb">--M</span></div>
        </div>
      </section>

      <section class="card col-3" id="ram">
        <div class="card-head">
          <span class="card-title">Unified Memory &amp; Swap</span>
          <span class="pill mono pill-ok" id="mem-pressure">Normal</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="mem-used">--% · --G</div>
          <div class="kpi-meta mono" id="mem-avail">--G free</div>
        </div>
        <div class="spark-wrap"><svg class="spark-svg" id="spark-ram" viewBox="0 0 240 44" preserveAspectRatio="none"></svg></div>
        <div class="sub-head" style="margin-bottom:4px">
          <span class="mono" id="mem-bar-used-lbl">Used --%</span>
          <span class="mono" id="mem-bar-free-lbl">Free --%</span>
        </div>
        <div class="bar-track">
          <div class="seg seg-used" id="bar-mem-used" style="width:0%"></div>
          <div class="seg seg-comp" id="bar-mem-comp" style="width:0%"></div>
        </div>
        <div class="kv-list">
          <div class="kv"><span class="kv-label"><span class="swatch" style="background:var(--cyan)"></span>App</span><span class="kv-val mono" id="mem-app">--G</span></div>
          <div class="kv"><span class="kv-label"><span class="swatch" style="background:var(--amber)"></span>Wired</span><span class="kv-val mono" id="mem-wired">--G</span></div>
          <div class="kv"><span class="kv-label"><span class="swatch" style="background:var(--violet)"></span>Compressed</span><span class="kv-val mono" id="mem-comp">--G</span></div>
          <div class="kv"><span class="kv-label"><span class="swatch" style="background:var(--green)"></span>Free</span><span class="kv-val mono" id="mem-free">--G</span></div>
        </div>
        <div class="sub-block">
          <div class="sub-head">
            <span class="mono" id="swap-io">Swap I/O: 0.0 / 0.0 MB/s</span>
            <span class="mono" id="swap-text">-- / --</span>
          </div>
          <div class="bar-track" style="margin-bottom:0"><div class="seg seg-swap" id="bar-swap" style="width:0%"></div></div>
        </div>
      </section>

      <section class="card col-3" id="network">
        <div class="card-head">
          <span class="card-title">Network</span>
          <span class="pill mono" id="vpn-badge">VPN: DOWN</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="net-rate">-- KB/s</div>
          <div class="kpi-meta mono" id="net-iface">en0 · --</div>
        </div>
        <div class="spark-wrap"><svg class="spark-svg" id="spark-net" viewBox="0 0 240 44" preserveAspectRatio="none"></svg></div>
        <div class="kv-list">
          <div class="kv"><span class="kv-label"><span class="swatch" style="background:var(--cyan)"></span>Down</span><span class="kv-val mono" id="net-rx">--</span></div>
          <div class="kv"><span class="kv-label"><span class="swatch" style="background:var(--amber)"></span>Up</span><span class="kv-val mono" id="net-tx">--</span></div>
          <div class="kv"><span class="kv-label">Peak ↓ / ↑</span><span class="kv-val mono" id="net-peak">-- / --</span></div>
          <div class="kv"><span class="kv-label">Sess ↓ / ↑</span><span class="kv-val mono" id="net-sess">-- / --</span></div>
          <div class="kv"><span class="kv-label">IPv4</span><span class="kv-val mono" id="net-ip">--</span></div>
          <div class="kv"><span class="kv-label">Sockets</span><span class="kv-val mono" id="net-conns">--</span></div>
        </div>
        <div class="sub-block">
          <div class="sub-head">
            <span>Local IPv6</span>
            <span class="mono truncate" id="net-ipv6" style="max-width:170px">--</span>
          </div>
        </div>
      </section>

      <section class="card col-4" id="battery">
        <div class="card-head">
          <span class="card-title" id="pwr-card-title">Battery &amp; Sensors</span>
          <span class="pill mono" id="batt-badge">--</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="batt-pct">--%</div>
          <div class="kpi-meta mono" id="batt-source">--</div>
        </div>
        <div class="bar-track"><div class="seg seg-batt" id="bar-batt" style="width:0%"></div></div>
        <div class="kv-list">
          <div class="kv"><span class="kv-label" id="pwr-k1">Capacity</span><span class="kv-val mono" id="batt-cap">--</span></div>
          <div class="kv"><span class="kv-label" id="pwr-k2">Cycles / Temp</span><span class="kv-val mono" id="batt-temp-v">--</span></div>
          <div class="kv"><span class="kv-label" id="pwr-k3">Power Flow</span><span class="kv-val mono" id="batt-watts">--</span></div>
          <div class="kv"><span class="kv-label" id="pwr-k4">Adapter</span><span class="kv-val mono" id="batt-adp">--</span></div>
        </div>
      </section>

      <section class="card col-4">
        <div class="card-head">
          <span class="card-title">Storage &amp; Disk I/O</span>
          <span class="pill mono pill-ok" id="disk-smart">SMART: --</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="disk-rw">R 0.0 · W 0.0</div>
          <div class="kpi-meta mono" id="disk-iops">0 / 0 IOPS</div>
        </div>
        <div class="spark-wrap"><svg class="spark-svg" id="spark-disk" viewBox="0 0 240 44" preserveAspectRatio="none"></svg></div>
        <div class="vol-list" id="vol-list"></div>
      </section>

      <section class="card col-4">
        <div class="card-head">
          <span class="card-title">Bluetooth &amp; World Clock</span>
          <span class="card-sub mono" id="bt-clock-sub">--</span>
        </div>
        <div class="bt-list" id="bt-list" style="margin-bottom:9px"></div>
        <div class="clock-list" id="clock-list"></div>
        <div class="clock-form">
          <input type="text" class="input mono" id="inp-tz" placeholder="Asia/Tokyo" style="flex:1" list="tz-suggestions">
          <datalist id="tz-suggestions">
            <option value="Asia/Dhaka"></option>
            <option value="Asia/Tokyo"></option>
            <option value="Asia/Singapore"></option>
            <option value="America/New_York"></option>
            <option value="America/Los_Angeles"></option>
            <option value="Europe/London"></option>
            <option value="Europe/Berlin"></option>
            <option value="UTC"></option>
          </datalist>
          <button type="button" class="btn mono" id="btn-add-tz">+ Zone</button>
        </div>
        <div class="clock-err mono" id="tz-err"></div>
      </section>

      <section class="card col-12" id="history">
        <div class="card-head">
          <span class="card-title">365-Day Peak History</span>
          <div class="controls">
            <button type="button" class="btn active" id="hist-m-cpu">CPU</button>
            <button type="button" class="btn" id="hist-m-gpu">GPU</button>
            <button type="button" class="btn" id="hist-m-ram">RAM</button>
            <span class="card-sub">|</span>
            <button type="button" class="btn active" id="hist-r-7">7D</button>
            <button type="button" class="btn" id="hist-r-30">30D</button>
            <button type="button" class="btn" id="hist-r-365">1Y</button>
          </div>
        </div>
        <div class="hist-chart" id="hist-chart"></div>
        <div class="hist-summary mono" id="hist-summary"></div>
      </section>

      <section class="card col-6">
        <div class="card-head">
          <span class="card-title">Top Processes (Top 8)</span>
          <div class="controls">
            <button type="button" class="btn active" id="btn-sort-cpu">By CPU</button>
            <button type="button" class="btn" id="btn-sort-ram">By RAM</button>
          </div>
        </div>
        <table>
          <thead>
            <tr><th>PID</th><th>Name</th><th class="num">CPU %</th><th class="num">RSS</th></tr>
          </thead>
          <tbody id="proc-tbody"></tbody>
        </table>
      </section>

      <section class="card col-6">
        <div class="card-head">
          <span class="card-title">Localhost Listening Ports</span>
          <span class="card-sub mono" id="port-count">0 open</span>
        </div>
        <table>
          <thead>
            <tr><th>PID</th><th>Command</th><th>Bind</th><th class="num">Port</th></tr>
          </thead>
          <tbody id="port-tbody"></tbody>
        </table>
      </section>
    </main>
    <footer class="footer">
      <span>mac-stats v1.1.0 &bull; Air-Gapped Localhost &bull; MIT License &bull; Built by Monowar Husain &middot; <a href="https://imono.pro.bd" target="_blank" rel="noopener noreferrer">iMono</a></span>
      <span class="mono">100% offline &middot; 127.0.0.1</span>
    </footer>
  </div>

  <script>
    (function () {
      "use strict";
      var SVG_NS = "http://www.w3.org/2000/svg";
      var MAX_POINTS = 30;
      var sortMode = "by_cpu";
      var histMetric = "peak_cpu";
      var histDays = 7;
      var pollMs = 2000;
      var pollTimer = null;
      var lastData = null;
      var rings = { cpu: [], gpu: [], ram: [], rx: [], tx: [], disk: [] };

      var el = function (id) { return document.getElementById(id); };
      function syncThemeBtn() {
        var cur = document.documentElement.getAttribute("data-theme") || "light";
        var btn = el("theme-toggle");
        clearNode(btn);
        var svg = document.createElementNS(SVG_NS, "svg");
        svg.setAttribute("width", "13");
        svg.setAttribute("height", "13");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("fill", "none");
        svg.setAttribute("stroke", "currentColor");
        svg.setAttribute("stroke-width", "1.5");
        svg.setAttribute("stroke-linecap", "round");
        svg.setAttribute("stroke-linejoin", "round");
        var p = document.createElementNS(SVG_NS, "path");
        p.setAttribute("d", cur === "dark"
          ? "M12 3v2M12 19v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M3 12h2M19 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z"
          : "M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z");
        svg.appendChild(p);
        btn.appendChild(svg);
        var txt = document.createTextNode(cur === "dark" ? "Light" : "Dark");
        btn.appendChild(txt);
      }
      syncThemeBtn();
      el("theme-toggle").addEventListener("click", function () {
        var cur = document.documentElement.getAttribute("data-theme") || "light";
        var next = cur === "dark" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", next);
        try { localStorage.setItem("mac-stats-theme", next); } catch (e) {}
        syncThemeBtn();
      });
      var fmtGiB = function (bytes) { return (bytes / 1073741824).toFixed(1) + "G"; };
      var fmtMem = function (bytes) {
        var mb = bytes / 1048576;
        return mb >= 1024 ? (mb / 1024).toFixed(2) + "G" : Math.round(mb) + "M";
      };
      var fmtRateKB = function (kbps) {
        return kbps >= 1024 ? (kbps / 1024).toFixed(2) + " MB/s" : kbps.toFixed(1) + " KB/s";
      };
      var clampPct = function (v) { return Math.max(0, Math.min(100, Number(v) || 0)); };
      var clearNode = function (node) { while (node.firstChild) node.removeChild(node.firstChild); };
      var fmtUptime = function (secs) {
        var s = Math.max(0, Math.floor(Number(secs) || 0));
        var d = Math.floor(s / 86400);
        var h = Math.floor((s % 86400) / 3600);
        var m = Math.floor((s % 3600) / 60);
        return d + "d " + h + "h " + m + "m";
      };

      function pushRing(arr, val) {
        arr.push(Number(val) || 0);
        if (arr.length > MAX_POINTS) arr.shift();
      }

      function renderSpark(svgId, seriesList, maxScale) {
        var svg = el(svgId);
        clearNode(svg);
        var w = 240, h = 44, pad = 3;
        var allVals = [];
        seriesList.forEach(function (s) { allVals = allVals.concat(s.values); });
        if (!allVals.length) return;
        var peak = maxScale > 0 ? maxScale : Math.max(10, Math.max.apply(null, allVals) * 1.15);

        seriesList.forEach(function (s) {
          var vals = s.values;
          if (!vals.length) return;
          var pts = [];
          var firstX = w;
          for (var i = 0; i < vals.length; i++) {
            var x = vals.length === 1 ? w : ((MAX_POINTS - vals.length + i) / (MAX_POINTS - 1)) * w;
            if (i === 0) firstX = x;
            var r = Math.max(0, Math.min(1, vals[i] / peak));
            var y = (h - pad) - r * (h - pad * 2);
            pts.push(x.toFixed(1) + "," + y.toFixed(1));
          }
          var area = document.createElementNS(SVG_NS, "polygon");
          area.setAttribute("fill", s.color);
          area.setAttribute("fill-opacity", "0.10");
          area.setAttribute("points", firstX.toFixed(1) + "," + h + " " + pts.join(" ") + " " + w + "," + h);
          svg.appendChild(area);
          var poly = document.createElementNS(SVG_NS, "polyline");
          poly.setAttribute("fill", "none");
          poly.setAttribute("stroke", s.color);
          poly.setAttribute("stroke-width", "1.5");
          poly.setAttribute("points", pts.join(" "));
          svg.appendChild(poly);
        });
      }

      function postConfig(patch, statusElId) {
        return fetch("/api/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
          cache: "no-store"
        })
          .then(function (resp) {
            return resp.json().then(function (body) {
              if (!resp.ok) throw new Error(body.error || ("HTTP " + resp.status));
              return body;
            });
          })
          .then(function (res) {
            if (statusElId) el(statusElId).textContent = "";
            poll();
            return res;
          })
          .catch(function (err) {
            if (statusElId) el(statusElId).textContent = String(err.message || err);
          });
      }

      el("btn-settings").addEventListener("click", function () {
        el("settings-drawer").classList.toggle("hidden");
        el("btn-settings").classList.toggle("active");
      });

      el("pill-cfg-row").querySelectorAll("button[data-pill]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var key = btn.getAttribute("data-pill");
          var cfg = (lastData && lastData.config && lastData.config.pill) || {};
          var patch = { pill: {} };
          patch.pill[key] = !Boolean(cfg[key]);
          postConfig(patch, "cfg-status");
        });
      });

      el("refresh-cfg-row").querySelectorAll("button[data-sec]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var sec = Number(btn.getAttribute("data-sec"));
          postConfig({ refresh_sec: sec }, "cfg-status");
        });
      });

      el("btn-alerts-enable").addEventListener("click", function () {
        var alerts = (lastData && lastData.config && lastData.config.alerts) || {};
        postConfig({ alerts: { enabled: !Boolean(alerts.enabled !== false) } }, "cfg-status");
      });

      el("btn-save-alerts").addEventListener("click", function () {
        postConfig({
          alerts: {
            cpu_threshold: Number(el("inp-cpu-th").value),
            ram_threshold: Number(el("inp-ram-th").value),
            battery_low: Number(el("inp-bat-th").value)
          }
        }, "cfg-status");
      });

      el("btn-add-tz").addEventListener("click", function () {
        var tz = (el("inp-tz").value || "").trim();
        if (!tz) return;
        var curr = (lastData && lastData.config && lastData.config.timezones) ? lastData.config.timezones.slice() : [];
        if (curr.indexOf(tz) === -1) curr.push(tz);
        postConfig({ timezones: curr }, "tz-err").then(function (res) {
          if (res && res.ok) el("inp-tz").value = "";
        });
      });

      el("btn-sort-cpu").addEventListener("click", function () {
        sortMode = "by_cpu";
        el("btn-sort-cpu").classList.add("active");
        el("btn-sort-ram").classList.remove("active");
        if (lastData) renderProcesses(lastData.processes);
      });
      el("btn-sort-ram").addEventListener("click", function () {
        sortMode = "by_ram";
        el("btn-sort-ram").classList.add("active");
        el("btn-sort-cpu").classList.remove("active");
        if (lastData) renderProcesses(lastData.processes);
      });

      var histMetricBtns = [["hist-m-cpu", "peak_cpu"], ["hist-m-gpu", "peak_gpu"], ["hist-m-ram", "peak_ram_pct"]];
      histMetricBtns.forEach(function (pair) {
        el(pair[0]).addEventListener("click", function () {
          histMetric = pair[1];
          histMetricBtns.forEach(function (p) { el(p[0]).classList.remove("active"); });
          el(pair[0]).classList.add("active");
          if (lastData) renderHistory(lastData.history || []);
        });
      });

      var histRangeBtns = [["hist-r-7", 7], ["hist-r-30", 30], ["hist-r-365", 365]];
      histRangeBtns.forEach(function (pair) {
        el(pair[0]).addEventListener("click", function () {
          histDays = pair[1];
          histRangeBtns.forEach(function (p) { el(p[0]).classList.remove("active"); });
          el(pair[0]).classList.add("active");
          if (lastData) renderHistory(lastData.history || []);
        });
      });

      el("btn-refresh").addEventListener("click", function () {
        var btn = el("btn-refresh");
        btn.textContent = "Refreshing...";
        fetch("/api/refresh", { method: "POST", cache: "no-store" })
          .then(function () { setTimeout(poll, 350); })
          .finally(function () { setTimeout(function () { btn.textContent = "Refresh"; }, 450); });
      });

      function renderCores(perCore) {
        var grid = el("core-grid");
        clearNode(grid);
        perCore.forEach(function (v, idx) {
          var pct = clampPct(v);
          var cell = document.createElement("div");
          cell.className = "core-cell";
          var head = document.createElement("div");
          head.className = "core-head mono";
          var lbl = document.createElement("span");
          lbl.textContent = "C" + idx;
          var val = document.createElement("span");
          val.textContent = pct.toFixed(0) + "%";
          head.appendChild(lbl);
          head.appendChild(val);
          var bar = document.createElement("div");
          bar.className = "core-bar";
          var fill = document.createElement("div");
          fill.className = "core-fill";
          fill.style.width = pct.toFixed(1) + "%";
          if (pct >= 90) fill.style.background = "var(--crimson)";
          else if (pct >= 75) fill.style.background = "var(--amber)";
          bar.appendChild(fill);
          cell.appendChild(head);
          cell.appendChild(bar);
          grid.appendChild(cell);
        });
      }

      function renderVolumes(volumes) {
        var list = el("vol-list");
        clearNode(list);
        if (!volumes.length) {
          var em = document.createElement("div");
          em.className = "empty-msg";
          em.textContent = "No volumes mounted";
          list.appendChild(em);
          return;
        }
        volumes.forEach(function (v) {
          var item = document.createElement("div");
          item.className = "vol-item";
          var top = document.createElement("div");
          top.className = "vol-top mono";
          var left = document.createElement("span");
          left.textContent = String(v.mount) + " (" + String(v.fstype || "apfs") + ")";
          var right = document.createElement("span");
          right.textContent = Number(v.used_gb).toFixed(1) + " / " + Number(v.total_gb).toFixed(1) + " GB (" + Number(v.used_percent).toFixed(0) + "%)";
          top.appendChild(left);
          top.appendChild(right);
          var track = document.createElement("div");
          track.className = "bar-track";
          track.style.marginBottom = "0";
          var seg = document.createElement("div");
          seg.className = "seg seg-used";
          var pct = clampPct(v.used_percent);
          seg.style.width = pct.toFixed(1) + "%";
          if (pct >= 90) seg.style.background = "var(--crimson)";
          else if (pct >= 80) seg.style.background = "var(--amber)";
          track.appendChild(seg);
          item.appendChild(top);
          item.appendChild(track);
          list.appendChild(item);
        });
      }

      function renderBluetooth(devices) {
        var list = el("bt-list");
        clearNode(list);
        if (!devices.length) {
          var empty = document.createElement("div");
          empty.className = "empty-msg";
          empty.textContent = "No connected Bluetooth devices";
          list.appendChild(empty);
          return;
        }
        devices.forEach(function (dev) {
          var item = document.createElement("div");
          item.className = "bt-item";
          var top = document.createElement("div");
          top.className = "bt-top";
          var name = document.createElement("span");
          name.textContent = String(dev.name || "Device") + " (" + String(dev.type || "BT") + ")";
          var pctVal = dev.battery_percent;
          var pctSpan = document.createElement("span");
          pctSpan.className = "mono";
          pctSpan.textContent = pctVal != null ? String(pctVal) + "%" : "--";
          top.appendChild(name);
          top.appendChild(pctSpan);
          item.appendChild(top);
          var track = document.createElement("div");
          track.className = "bar-track";
          track.style.marginBottom = "0";
          var seg = document.createElement("div");
          seg.className = "seg seg-batt";
          var pctClamped = pctVal != null ? clampPct(pctVal) : 0;
          seg.style.width = pctClamped.toFixed(0) + "%";
          if (pctVal != null && pctClamped <= 20) seg.style.background = "var(--crimson)";
          else if (pctVal != null && pctClamped <= 35) seg.style.background = "var(--amber)";
          track.appendChild(seg);
          item.appendChild(track);
          var details = dev.details || {};
          var keys = Object.keys(details);
          if (keys.length) {
            var sub = document.createElement("div");
            sub.className = "bt-sub mono";
            sub.textContent = keys.map(function (k) { return k.toUpperCase() + " " + details[k] + "%"; }).join(" · ");
            item.appendChild(sub);
          }
          list.appendChild(item);
        });
      }

      function renderClocks(clocks) {
        var list = el("clock-list");
        clearNode(list);
        clocks.forEach(function (c) {
          var row = document.createElement("div");
          row.className = "clock-item";
          var left = document.createElement("div");
          var city = document.createElement("div");
          city.className = "clock-city";
          city.textContent = String(c.label || c.zone);
          var meta = document.createElement("div");
          meta.className = "clock-meta mono";
          meta.textContent = String(c.date || "") + " · " + String(c.abbr || "");
          left.appendChild(city);
          left.appendChild(meta);

          var right = document.createElement("div");
          right.className = "clock-right";
          var tm = document.createElement("span");
          tm.className = "clock-time mono";
          tm.textContent = String(c.time_24 || "--:--");
          right.appendChild(tm);
          if (clocks.length > 1) {
            var rm = document.createElement("button");
            rm.type = "button";
            rm.className = "btn mono";
            rm.textContent = "×";
            rm.title = "Remove " + String(c.zone);
            rm.addEventListener("click", function () {
              var next = clocks.map(function (x) { return x.zone; }).filter(function (z) { return z !== c.zone; });
              postConfig({ timezones: next }, "tz-err");
            });
            right.appendChild(rm);
          }
          row.appendChild(left);
          row.appendChild(right);
          list.appendChild(row);
        });
      }

      function renderHistory(history) {
        var chart = el("hist-chart");
        var summary = el("hist-summary");
        clearNode(chart);
        clearNode(summary);
        var slice = history.slice(-histDays);
        if (!slice.length) {
          var empty = document.createElement("div");
          empty.className = "empty-msg";
          empty.textContent = "Collecting daily peak records...";
          chart.appendChild(empty);
          return;
        }
        var maxVal = 0;
        var latestTherm = slice[slice.length - 1].max_thermal || "Nominal";
        slice.forEach(function (row) {
          var v = Number(row[histMetric] || 0);
          if (v > maxVal) maxVal = v;
          var col = document.createElement("div");
          col.className = "hist-bar-col";
          col.title = String(row.date) + ": " + v.toFixed(1) + "%";
          var bar = document.createElement("div");
          bar.className = "hist-bar";
          bar.style.height = Math.max(3, Math.min(100, v)).toFixed(1) + "%";
          if (v >= 90) bar.classList.add("crimson");
          else if (v >= 75) bar.classList.add("amber");
          col.appendChild(bar);
          if (slice.length <= 14) {
            var lbl = document.createElement("div");
            lbl.className = "hist-lbl mono";
            lbl.textContent = String(row.date).slice(5);
            col.appendChild(lbl);
          }
          chart.appendChild(col);
        });
        [
          "Window: " + slice.length + " day(s)",
          "Max Peak: " + maxVal.toFixed(1) + "%",
          "Latest Thermal Peak: " + latestTherm
        ].forEach(function (txt) {
          var s = document.createElement("span");
          s.textContent = txt;
          summary.appendChild(s);
        });
      }

      function renderProcesses(procs) {
        var tbody = el("proc-tbody");
        clearNode(tbody);
        var list = (procs && procs[sortMode]) ? procs[sortMode] : [];
        if (!list.length) {
          var er = document.createElement("tr");
          var ec = document.createElement("td");
          ec.colSpan = 4;
          ec.textContent = "No process data";
          er.appendChild(ec);
          tbody.appendChild(er);
          return;
        }
        list.forEach(function (p) {
          var tr = document.createElement("tr");
          var tdPid = document.createElement("td");
          tdPid.className = "mono";
          tdPid.textContent = String(p.pid);
          var tdName = document.createElement("td");
          tdName.className = "truncate";
          tdName.textContent = String(p.name || "");
          var tdCpu = document.createElement("td");
          tdCpu.className = "num mono";
          tdCpu.textContent = Number(p.cpu_percent || 0).toFixed(1) + "%";
          var tdRss = document.createElement("td");
          tdRss.className = "num mono";
          tdRss.textContent = fmtMem(Number(p.rss || 0));
          tr.appendChild(tdPid);
          tr.appendChild(tdName);
          tr.appendChild(tdCpu);
          tr.appendChild(tdRss);
          tbody.appendChild(tr);
        });
      }

      function renderPorts(ports) {
        var tbody = el("port-tbody");
        clearNode(tbody);
        el("port-count").textContent = String(ports.length) + " open";
        if (!ports.length) {
          var er = document.createElement("tr");
          var ec = document.createElement("td");
          ec.colSpan = 4;
          ec.textContent = "No listening TCP ports detected";
          er.appendChild(ec);
          tbody.appendChild(er);
          return;
        }
        ports.slice(0, 12).forEach(function (item) {
          var tr = document.createElement("tr");
          var tdPid = document.createElement("td");
          tdPid.className = "mono";
          tdPid.textContent = String(item.pid);
          var tdCmd = document.createElement("td");
          tdCmd.className = "truncate";
          tdCmd.textContent = String(item.command || "");
          var tdAddr = document.createElement("td");
          tdAddr.className = "mono";
          tdAddr.textContent = String(item.address || "*");
          var tdPort = document.createElement("td");
          tdPort.className = "num mono";
          tdPort.textContent = String(item.port);
          tr.appendChild(tdPid);
          tr.appendChild(tdCmd);
          tr.appendChild(tdAddr);
          tr.appendChild(tdPort);
          tbody.appendChild(tr);
        });
      }

      function syncSettingsUI(cfg) {
        if (!cfg) return;
        var pill = cfg.pill || {};
        el("pill-cfg-row").querySelectorAll("button[data-pill]").forEach(function (btn) {
          var k = btn.getAttribute("data-pill");
          btn.classList.toggle("active", Boolean(pill[k]));
        });
        var refSec = Number(cfg.refresh_sec || 2.0);
        el("refresh-cfg-row").querySelectorAll("button[data-sec]").forEach(function (btn) {
          btn.classList.toggle("active", Number(btn.getAttribute("data-sec")) === refSec);
        });
        var targetMs = Math.max(1500, Math.round(refSec * 1000));
        if (targetMs !== pollMs) {
          pollMs = targetMs;
          if (pollTimer) clearInterval(pollTimer);
          pollTimer = setInterval(poll, pollMs);
        }
        var alerts = cfg.alerts || {};
        var aBtn = el("btn-alerts-enable");
        aBtn.textContent = alerts.enabled !== false ? "Alerts: ON" : "Alerts: OFF";
        aBtn.classList.toggle("active", alerts.enabled !== false);
        if (document.activeElement !== el("inp-cpu-th")) el("inp-cpu-th").value = String(alerts.cpu_threshold || 85);
        if (document.activeElement !== el("inp-ram-th")) el("inp-ram-th").value = String(alerts.ram_threshold || 85);
        if (document.activeElement !== el("inp-bat-th")) el("inp-bat-th").value = String(alerts.battery_low || 20);
      }

      function render(data) {
        lastData = data;
        syncSettingsUI(data.config);
        el("app-version").textContent = "v" + String(data.version || "1.1.0");
        el("host-badge").textContent = window.location.host || "127.0.0.1:4598";
        el("updated-at").textContent = "SYNC " + new Date((data.timestamp || 0) * 1000).toLocaleTimeString();

        var sensors = data.sensors || {};
        var therm = String(sensors.thermal || "Nominal");
        var thermPill = el("thermal-pill");
        thermPill.className = "pill mono";
        thermPill.textContent = "THERMAL: " + therm.toUpperCase();
        if (therm === "Critical" || therm === "Serious") thermPill.classList.add("pill-crimson");
        else if (therm === "Fair") thermPill.classList.add("pill-amber");
        else thermPill.classList.add("pill-ok");

        el("fan-pill").textContent = "FAN: " + String(sensors.fan || "Fanless").toUpperCase();

        var caffPill = el("caff-pill");
        caffPill.className = "pill mono";
        if (sensors.caffeinate_active) {
          caffPill.textContent = "CAFFEINATE: ON";
          caffPill.classList.add("pill-amber");
        } else if (sensors.prevent_idle_sleep) {
          caffPill.textContent = "IDLE SLEEP: HELD";
          caffPill.classList.add("pill-amber");
        } else {
          caffPill.textContent = "CAFFEINATE: OFF";
        }

        var cpu = data.cpu || {};
        var cpuTot = Number(cpu.total_percent || 0);
        pushRing(rings.cpu, cpuTot);
        renderSpark("spark-cpu", [{ values: rings.cpu, color: cpuTot >= 85 ? "#ff3b30" : (cpuTot >= 65 ? "#ff9500" : "#007aff") }], 100);
        el("cpu-cores").textContent = String(cpu.logical_cores || 0) + "L/" + String(cpu.physical_cores || 0) + "P";
        el("cpu-total").textContent = cpuTot.toFixed(1) + "%";
        var load = cpu.load_avg || [0, 0, 0];
        el("cpu-load").textContent = "Load " + load.map(function (x) { return Number(x).toFixed(2); }).join(" · ");
        el("sum-cpu").textContent = cpuTot.toFixed(1) + "%";
        el("sum-cpu-sub").textContent = "Load " + load.map(function (x) { return Number(x).toFixed(2); }).join(" · ");
        el("cpu-us").textContent = Number(cpu.user_percent || 0).toFixed(1) + " / " + Number(cpu.system_percent || 0).toFixed(1) + "%";
        el("cpu-idle").textContent = Number(cpu.idle_percent || 0).toFixed(1) + "%";
        el("cpu-uptime").textContent = String(cpu.uptime_text || fmtUptime(data.uptime_seconds));
        el("cpu-pt").textContent = String(cpu.process_count || 0) + " / " + String(cpu.thread_count || 0);
        el("bar-cpu-user").style.width = clampPct(cpu.user_percent).toFixed(1) + "%";
        el("bar-cpu-sys").style.width = clampPct(cpu.system_percent).toFixed(1) + "%";
        renderCores(cpu.per_core || []);

        var gpu = data.gpu || {};
        var gpuTitle = String(gpu.name || "N/A") + (gpu.cores ? " (" + gpu.cores + "C)" : "");
        el("gpu-name").textContent = gpuTitle;
        if (gpu.available && gpu.device_percent != null) {
          var gpuPct = Number(gpu.device_percent);
          pushRing(rings.gpu, gpuPct);
          renderSpark("spark-gpu", [{ values: rings.gpu, color: gpuPct >= 85 ? "#ff3b30" : "#007aff" }], 100);
          el("gpu-pct").textContent = gpuPct.toFixed(0) + "%";
          el("bar-gpu").style.width = clampPct(gpuPct).toFixed(1) + "%";
          el("gpu-ren").textContent = gpu.renderer_percent != null ? Number(gpu.renderer_percent).toFixed(0) + "%" : "N/A";
          el("gpu-til").textContent = gpu.tiler_percent != null ? Number(gpu.tiler_percent).toFixed(0) + "%" : "N/A";
        } else {
          pushRing(rings.gpu, 0);
          renderSpark("spark-gpu", [{ values: rings.gpu, color: "#64748b" }], 100);
          el("gpu-pct").textContent = "N/A";
          el("bar-gpu").style.width = "0%";
          el("gpu-ren").textContent = "N/A";
          el("gpu-til").textContent = "N/A";
        }
        el("gpu-mem").textContent = gpu.memory_used_mb != null ? Number(gpu.memory_used_mb).toFixed(0) + "M used" : "N/A";
        el("gpu-used-mb").textContent = gpu.memory_used_mb != null ? Number(gpu.memory_used_mb).toFixed(0) + "M" : "N/A";
        el("gpu-alloc-mb").textContent = gpu.memory_alloc_mb != null ? Number(gpu.memory_alloc_mb).toFixed(0) + "M" : "N/A";

        var mem = data.memory || {};
        var totalMem = Math.max(1, Number(mem.total || 1));
        var ramPct = clampPct(mem.used_pct != null ? mem.used_pct : mem.used_percent);
        var freePct = Math.max(0, 100 - ramPct);
        pushRing(rings.ram, ramPct);
        renderSpark("spark-ram", [{ values: rings.ram, color: ramPct >= 90 ? "#ff3b30" : (ramPct >= 75 ? "#ff9500" : "#007aff") }], 100);
        var pLabel = String(mem.pressure_level || mem.pressure || "Normal");
        var pPct = Number(mem.pressure_pct || 0);
        var pBadge = el("mem-pressure");
        pBadge.className = "pill mono";
        pBadge.textContent = pLabel.toUpperCase() + " (" + pPct.toFixed(0) + "%)";
        if (pLabel === "Critical") pBadge.classList.add("pill-crimson");
        else if (pLabel === "Warn") pBadge.classList.add("pill-amber");
        else pBadge.classList.add("pill-ok");

        el("mem-used").textContent = ramPct.toFixed(1) + "% · " + Number(mem.used_gb || 0).toFixed(2) + "G";
        el("mem-avail").textContent = Number(mem.free_gb || 0).toFixed(2) + "G free / " + fmtGiB(totalMem);
        el("sum-ram").textContent = Number(mem.used_gb || 0).toFixed(2) + "G";
        el("sum-ram-sub").textContent = ramPct.toFixed(1) + "% used · " + Number(mem.free_gb || 0).toFixed(2) + "G free";
        el("mem-bar-used-lbl").textContent = "Used " + ramPct.toFixed(1) + "% (" + Number(mem.used_gb || 0).toFixed(2) + "G)";
        el("mem-bar-free-lbl").textContent = "Free " + freePct.toFixed(1) + "% (" + Number(mem.free_gb || 0).toFixed(2) + "G)";
        el("mem-app").textContent = Number(mem.app_gb || 0).toFixed(2) + "G";
        el("mem-wired").textContent = Number(mem.wired_gb || 0).toFixed(2) + "G";
        el("mem-comp").textContent = Number(mem.compressed_gb || 0).toFixed(2) + "G";
        el("mem-free").textContent = Number(mem.free_gb || 0).toFixed(2) + "G";
        var usedSolidPct = clampPct(((mem.used || 0) / totalMem) * 100);
        var compPct = clampPct(Math.min(usedSolidPct, ((mem.compressed || 0) / totalMem) * 100));
        el("bar-mem-used").style.width = Math.max(0, usedSolidPct - compPct).toFixed(1) + "%";
        el("bar-mem-comp").style.width = compPct.toFixed(1) + "%";
        el("swap-io").textContent = "Swap I/O: " + Number(mem.swap_in_mb_s || 0).toFixed(1) + " / " + Number(mem.swap_out_mb_s || 0).toFixed(1) + " MB/s";
        el("swap-text").textContent = fmtGiB(mem.swap_used || 0) + " / " + fmtGiB(mem.swap_total || 0);
        el("bar-swap").style.width = clampPct(mem.swap_percent).toFixed(1) + "%";

        var net = data.network || {};
        var conns = data.connections || {};
        pushRing(rings.rx, Number(net.rx_kb_s || 0));
        pushRing(rings.tx, Number(net.tx_kb_s || 0));
        renderSpark("spark-net", [{ values: rings.rx, color: "#007aff" }, { values: rings.tx, color: "#ff9500" }], 0);
        el("net-rate").textContent = fmtRateKB(Number(net.rx_kb_s || 0));
        el("net-iface").textContent = String(net.primary_interface || "--") + " · " + String(net.lan_ip || "Offline");
        el("sum-net").textContent = fmtRateKB(Number(net.rx_kb_s || 0));
        el("sum-net-sub").textContent = "↑ " + fmtRateKB(Number(net.tx_kb_s || 0)) + " · " + String(net.primary_interface || "--");
        el("net-rx").textContent = fmtRateKB(Number(net.rx_kb_s || 0));
        el("net-tx").textContent = fmtRateKB(Number(net.tx_kb_s || 0));
        el("net-peak").textContent = fmtRateKB(Number(net.peak_rx_kb_s || 0)) + " / " + fmtRateKB(Number(net.peak_tx_kb_s || 0));
        el("net-sess").textContent = fmtMem(Number(net.session_rx_bytes || 0)) + " / " + fmtMem(Number(net.session_tx_bytes || 0));
        el("net-ip").textContent = String(net.lan_ip || "Offline");
        el("net-conns").textContent = String(conns.tcp || 0) + "T / " + String(conns.udp || 0) + "U";
        el("net-ipv6").textContent = String(net.lan_ipv6 || "--");
        var vpnBadge = el("vpn-badge");
        vpnBadge.className = "pill mono";
        if (net.vpn_active) {
          vpnBadge.textContent = "VPN: UP (" + (net.vpn_interfaces || []).join(",") + ")";
          vpnBadge.classList.add("pill-ok");
        } else {
          vpnBadge.textContent = "VPN: DOWN";
        }

        var disk = data.disk || {};
        pushRing(rings.disk, Number(disk.read_mb_s || 0) + Number(disk.write_mb_s || 0));
        renderSpark("spark-disk", [{ values: rings.disk, color: "#34c759" }], 0);
        el("disk-smart").textContent = "SMART: " + String(data.smart_status || "Unknown");
        el("disk-rw").textContent = "R " + Number(disk.read_mb_s || 0).toFixed(1) + " · W " + Number(disk.write_mb_s || 0).toFixed(1) + " MB/s";
        el("disk-iops").textContent = Number(disk.read_iops || 0).toFixed(0) + "R / " + Number(disk.write_iops || 0).toFixed(0) + "W IOPS";
        renderVolumes(data.volumes || []);

        var batt = data.battery || {};
        var battBadge = el("batt-badge");
        battBadge.className = "pill mono";
        if (!batt.has_battery) {
          el("pwr-card-title").textContent = "System Uptime & Sensors";
          el("batt-pct").textContent = fmtUptime(data.uptime_seconds);
          el("batt-source").textContent = "Desktop · AC Power";
          el("sum-batt").textContent = "AC Only";
          el("sum-batt-sub").textContent = "Uptime " + fmtUptime(data.uptime_seconds);
          el("bar-batt").style.width = "100%";
          battBadge.textContent = "AC ONLY";
          battBadge.classList.add("pill-ok");
          el("pwr-k1").textContent = "Thermal / Fan";
          el("batt-cap").textContent = therm + " · " + String(sensors.fan || "Fanless");
          el("pwr-k2").textContent = "Assertions";
          el("batt-temp-v").textContent = String(sensors.assertion_count || 0);
          el("pwr-k3").textContent = "Caffeinate";
          el("batt-watts").textContent = sensors.caffeinate_active ? "Active" : "Off";
          el("pwr-k4").textContent = "Idle Sleep";
          el("batt-adp").textContent = sensors.prevent_idle_sleep ? "Prevented" : "Allowed";
        } else {
          el("pwr-card-title").textContent = "Battery & Sensors";
          var bPct = clampPct(batt.percent);
          var pw = Number(batt.power_w != null ? batt.power_w : (batt.watts || 0));
          var pwBadge = Math.abs(pw) < 0.05 ? "0.0W" : (pw > 0 ? "+" + pw.toFixed(1) + "W" : pw.toFixed(1) + "W");
          var stateLbl = String(batt.status || batt.state_label || "Discharging");
          el("batt-pct").textContent = bPct.toFixed(0) + "% (" + pwBadge + ")";
          el("batt-source").textContent = String(batt.source || "Battery") + " · " + String(batt.time_remaining || "--");
          el("sum-batt").textContent = pwBadge;
          el("sum-batt-sub").textContent = bPct.toFixed(0) + "% · " + stateLbl;
          el("bar-batt").style.width = bPct.toFixed(1) + "%";
          battBadge.textContent = stateLbl.toUpperCase() + " · " + pwBadge;
          if (pw > 0.05 || batt.charging) battBadge.classList.add("pill-ok");
          else if (pw < -0.05) battBadge.classList.add("pill-crimson");
          else if (batt.state === "hold_ac") battBadge.classList.add("pill-amber");
          else battBadge.classList.add("pill-ok");

          el("pwr-k1").textContent = "Capacity";
          var bHealth = batt.health_pct != null ? batt.health_pct : batt.health_percent;
          var capTxt = (batt.max_capacity_mah != null ? String(batt.max_capacity_mah) : "--") + "/" + (batt.design_capacity_mah != null ? String(batt.design_capacity_mah) : "--") + "mAh";
          el("batt-cap").textContent = capTxt + " (" + (bHealth != null ? Number(bHealth).toFixed(0) + "%" : "--") + ")";
          el("pwr-k2").textContent = "Cycles / Temp";
          var tempStr = batt.temp_c != null ? Number(batt.temp_c).toFixed(1) + "°C/" + Number(batt.temp_f).toFixed(0) + "°F" : "N/A";
          el("batt-temp-v").textContent = (batt.cycle_count != null ? String(batt.cycle_count) + "c" : "--") + " · " + tempStr;
          el("pwr-k3").textContent = "Power Flow";
          var pwLong = Math.abs(pw) < 0.005 ? "0.00W" : (pw > 0 ? "+" + pw.toFixed(2) + "W" : pw.toFixed(2) + "W");
          el("batt-watts").textContent = pwLong + " · " + String(batt.current_ma || 0) + "mA · " + Number(batt.voltage_v || 0).toFixed(2) + "V";
          el("pwr-k4").textContent = "Adapter";
          var adp = batt.adapter || {};
          el("batt-adp").textContent = Number(adp.power_w || 0).toFixed(1) + "/" + String(adp.watts_max || 0) + "W · " + Number(adp.voltage_v || 0).toFixed(1) + "V · " + String(adp.current_ma || 0) + "mA";
        }

        var btList = data.bluetooth || [];
        var clocksList = data.clocks || [];
        el("bt-clock-sub").textContent = String(btList.length) + " BT · " + String(clocksList.length) + " TZ";
        renderBluetooth(btList);
        renderClocks(clocksList);
        renderHistory(data.history || []);
        renderProcesses(data.processes);
        renderPorts(data.ports || []);
      }

      function poll() {
        fetch("/api/stats", { cache: "no-store" })
          .then(function (resp) {
            if (!resp.ok) throw new Error("HTTP " + resp.status);
            return resp.json();
          })
          .then(function (data) {
            el("conn-pill").classList.remove("pill-crimson");
            el("conn-pill").classList.add("pill-ok");
            el("conn-label").textContent = "LIVE · " + (pollMs / 1000).toFixed(1).replace(".0", "") + "s";
            render(data);
          })
          .catch(function () {
            el("conn-pill").classList.remove("pill-ok");
            el("conn-pill").classList.add("pill-crimson");
            el("conn-label").textContent = "OFFLINE";
          });
      }

      poll();
      pollTimer = setInterval(poll, pollMs);
    })();
  </script>
</body>
</html>
"""

class LocalStatsServer(ThreadingHTTPServer):
    """Hardened localhost-only HTTP server carrying a reference to TelemetryCollector."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple,
        RequestHandlerClass: Any,
        collector: TelemetryCollector,
    ) -> None:
        self.collector = collector
        super().__init__(server_address, RequestHandlerClass)
        self.port = int(self.server_address[1])
        self.allowed_hosts = {f"{BIND_HOST}:{self.port}", f"localhost:{self.port}"}


class StatsRequestHandler(BaseHTTPRequestHandler):
    """Serve hardened local dashboard and /api/stats JSON with Host validation."""

    server: LocalStatsServer

    def log_message(self, format: str, *args: Any) -> None:
        """Silence default BaseHTTPRequestHandler stderr logging."""
        return

    def _is_valid_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host in self.server.allowed_hosts

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.send_header("X-Powered-By", f"{APP_VENDOR}/{APP_NAME}")

    def _send_bytes(self, status: HTTPStatus, content_type: str, payload: bytes, head_only: bool = False) -> None:
        self.send_response(int(status))
        self._send_security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if not head_only:
            self.wfile.write(payload)

    def _handle_read(self, head_only: bool = False) -> None:
        if not self._is_valid_host():
            self._send_bytes(
                HTTPStatus.FORBIDDEN,
                "application/json; charset=utf-8",
                b'{"error":"Forbidden host"}',
                head_only=head_only,
            )
            return

        path = self.path.split("?", 1)[0]
        if path == "/api/stats":
            body = json.dumps(self.server.collector.get_snapshot()).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", body, head_only=head_only)
            return
        if path == "/":
            self._send_bytes(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                DASHBOARD_HTML.encode("utf-8"),
                head_only=head_only,
            )
            return
        self._send_bytes(
            HTTPStatus.NOT_FOUND,
            "application/json; charset=utf-8",
            b'{"error":"Not found"}',
            head_only=head_only,
        )

    def do_GET(self) -> None:
        self._handle_read(head_only=False)

    def do_HEAD(self) -> None:
        self._handle_read(head_only=True)

    def do_POST(self) -> None:
        if not self._is_valid_host():
            self._send_bytes(
                HTTPStatus.FORBIDDEN,
                "application/json; charset=utf-8",
                b'{"error":"Forbidden host"}',
            )
            return
        path = self.path.split("?", 1)[0]
        if path == "/api/refresh":
            self.server.collector.trigger_slow_refresh()
            self._send_bytes(
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                b'{"ok":true}',
            )
            return
        if path == "/api/config":
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", b'{"error":"Invalid Content-Length"}')
                return
            if length <= 0 or length > 16384:
                self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", b'{"error":"Invalid payload size"}')
                return
            raw_body = self.rfile.read(length)
            try:
                patch = json.loads(raw_body.decode("utf-8"))
                updated = self.server.collector.update_config(patch)
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", b'{"error":"Invalid JSON"}')
                return
            except ValueError as exc:
                err = json.dumps({"error": str(exc)}).encode("utf-8")
                self._send_bytes(HTTPStatus.BAD_REQUEST, "application/json; charset=utf-8", err)
                return
            resp = json.dumps(
                {
                    "ok": True,
                    "config": updated,
                    "clocks": collect_world_clocks(updated.get("timezones")),
                }
            ).encode("utf-8")
            self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", resp)
            return
        self._send_bytes(
            HTTPStatus.NOT_FOUND,
            "application/json; charset=utf-8",
            b'{"error":"Not found"}',
        )


def bind_local_server(collector: TelemetryCollector, preferred_port: int = DEFAULT_PORT) -> LocalStatsServer:
    """Probe preferred_port..PORT_FALLBACK_MAX on 127.0.0.1 and return bound server."""
    end_port = max(preferred_port + 12, PORT_FALLBACK_MAX) if preferred_port > PORT_FALLBACK_MAX else PORT_FALLBACK_MAX
    last_err: Optional[OSError] = None
    for candidate in range(preferred_port, end_port + 1):
        try:
            return LocalStatsServer((BIND_HOST, candidate), StatsRequestHandler, collector)
        except OSError as exc:
            last_err = exc
            continue
    raise OSError(f"No available port in {preferred_port}..{end_port}: {last_err}")


def _fmt_signed_watts(watts: float, decimals: int = 1) -> str:
    """Format battery power flow cleanly as +X.XW, -X.XW, or 0.0W."""
    threshold = 0.05 if decimals == 1 else 0.005
    if abs(watts) < threshold:
        return f"{0.0:.{decimals}f}W"
    return f"{watts:+.{decimals}f}W"


def _autorelease_pool() -> Any:
    """Return objc.autorelease_pool() context manager when PyObjC is available."""
    if objc is not None and hasattr(objc, "autorelease_pool"):
        return objc.autorelease_pool()
    return nullcontext()


class MacStatsApp(rumps.App):
    """Notch-safe macOS menu bar widget with NSRunLoopCommonModes live updates."""

    MAX_BT_SLOTS = 6
    MAX_CLOCK_SLOTS = 8
    MAX_PROC_SLOTS = 5

    def __init__(
        self,
        collector: TelemetryCollector,
        server: LocalStatsServer,
        guard: SingleInstanceGuard,
    ) -> None:
        icon_file = resource_path("assets/menubarTemplate.png")
        self._has_template_icon = icon_file.is_file()
        super().__init__(
            APP_NAME,
            title="--% · --% · --" if self._has_template_icon else "◈ --% · --% · --",
            icon=str(icon_file) if self._has_template_icon else None,
            template=True if self._has_template_icon else None,
            quit_button=None,
        )
        self.collector = collector
        self.server = server
        self.guard = guard
        self.port = server.port
        self.alert_manager = AlertManager()

        self.cpu_item = rumps.MenuItem("CPU: --%", callback=None)
        self.load_item = rumps.MenuItem("Load: -- · -- · --", callback=None)
        self.gpu_item = rumps.MenuItem("GPU: --", callback=None)
        self.gpu_sub_hist = rumps.MenuItem("▁▁▁▁▁▁▁▁  Utilisation: --%", callback=None)
        self.gpu_sub_split = rumps.MenuItem("Renderer: --% | Tiler: --%", callback=None)
        self.gpu_sub_mem = rumps.MenuItem("Memory Usage: -- / -- MB", callback=None)
        self.gpu_sub_chart = rumps.MenuItem("Open GPU Charts ↗", callback=self._make_open_section("gpu"))
        for sub_item in (
            self.gpu_sub_hist,
            self.gpu_sub_split,
            self.gpu_sub_mem,
            rumps.separator,
            self.gpu_sub_chart,
        ):
            self.gpu_item.add(sub_item)
        self.ram_item = rumps.MenuItem("RAM: --G / --G (--%)", callback=None)
        self.ram_sub_hist = rumps.MenuItem("▁▁▁▁▁▁▁▁  Pressure: -- (--%)", callback=None)
        self.ram_sub_used = rumps.MenuItem("Used: -- GB (--%) | Free: -- GB", callback=None)
        self.ram_sub_split = rumps.MenuItem("App: --G | Wired: --G | Comp: --G | Swap: --M", callback=None)
        self.ram_sub_procs_hdr = rumps.MenuItem("Top RAM Processes", callback=None)
        self.ram_sub_procs = [rumps.MenuItem("  --", callback=None) for _ in range(self.MAX_PROC_SLOTS)]
        self.ram_sub_chart = rumps.MenuItem("Open RAM Charts ↗", callback=self._make_open_section("ram"))
        for sub_item in (
            self.ram_sub_hist,
            self.ram_sub_used,
            self.ram_sub_split,
            rumps.separator,
            self.ram_sub_procs_hdr,
            *self.ram_sub_procs,
            rumps.separator,
            self.ram_sub_chart,
        ):
            self.ram_item.add(sub_item)
        self.swap_item = rumps.MenuItem("Swap: --G / --G", callback=None)
        self.disk_item = rumps.MenuItem("Disk /: -- / -- GB", callback=None)
        self.net_item = rumps.MenuItem("Net: --", callback=None)
        self.net_sub_hist = rumps.MenuItem("▁▁▁▁▁▁▁▁  ↓ 0.0 KB/s · ↑ 0.0 KB/s", callback=None)
        self.net_sub_totals = rumps.MenuItem("Total Down: 0.00 GB | Total Up: 0.00 GB", callback=None)
        self.net_sub_iface = rumps.MenuItem("Interface: -- · --", callback=None)
        self.net_sub_ip = rumps.MenuItem("Local IP: -- · VPN: --", callback=None)
        self.net_sub_chart = rumps.MenuItem("Open Network Charts ↗", callback=self._make_open_section("network"))
        for sub_item in (
            self.net_sub_hist,
            self.net_sub_totals,
            self.net_sub_iface,
            self.net_sub_ip,
            rumps.separator,
            self.net_sub_chart,
        ):
            self.net_item.add(sub_item)
        self.batt_item = rumps.MenuItem("Battery: --", callback=None)
        self.batt_sub_hist = rumps.MenuItem("History: ▁▁▁▁▁▁▁▁ --%", callback=None)
        self.batt_sub_source = rumps.MenuItem("Source: -- · Time: --", callback=None)
        self.batt_sub_cap = rumps.MenuItem("Capacity: -- / -- mAh (--%)", callback=None)
        self.batt_sub_power = rumps.MenuItem("Power: 0.00 W | Current: 0 mA | Voltage: 0.00 V", callback=None)
        self.batt_sub_health = rumps.MenuItem("Cycles: -- | Temp: --", callback=None)
        self.batt_sub_adp_hdr = rumps.MenuItem("Power Adapter", callback=None)
        self.batt_sub_adp_1 = rumps.MenuItem("  Charging: -- · Power: -- / -- W", callback=None)
        self.batt_sub_adp_2 = rumps.MenuItem("  Current: -- mA · Voltage: -- V", callback=None)
        self.batt_sub_procs_hdr = rumps.MenuItem("Top CPU Processes", callback=None)
        self.batt_sub_procs = [rumps.MenuItem("  --", callback=None) for _ in range(self.MAX_PROC_SLOTS)]
        self.batt_sub_chart = rumps.MenuItem("Open Battery Charts ↗", callback=self._make_open_section("battery"))
        for sub_item in (
            self.batt_sub_hist,
            self.batt_sub_source,
            self.batt_sub_cap,
            self.batt_sub_power,
            self.batt_sub_health,
            rumps.separator,
            self.batt_sub_adp_hdr,
            self.batt_sub_adp_1,
            self.batt_sub_adp_2,
            rumps.separator,
            self.batt_sub_procs_hdr,
            *self.batt_sub_procs,
            rumps.separator,
            self.batt_sub_chart,
        ):
            self.batt_item.add(sub_item)
        self.therm_item = rumps.MenuItem("Thermal: --", callback=None)

        self.proc_header = rumps.MenuItem("Top Processes", callback=None)
        self.proc_items = [rumps.MenuItem("  --", callback=None) for _ in range(self.MAX_PROC_SLOTS)]

        # Pre-allocate persistent Bluetooth & World Clock slots so menus update in-place.
        self.bt_menu = rumps.MenuItem("Bluetooth")
        self.bt_slots = [rumps.MenuItem("No connected devices" if i == 0 else "  --", callback=None) for i in range(self.MAX_BT_SLOTS)]
        for idx, slot in enumerate(self.bt_slots):
            self.bt_menu.add(slot)
            if idx > 0:
                self._set_item_hidden(slot, True)

        self.clock_menu = rumps.MenuItem("World Clock")
        self.clock_slots = [rumps.MenuItem("Loading..." if i == 0 else "  --", callback=None) for i in range(self.MAX_CLOCK_SLOTS)]
        for idx, slot in enumerate(self.clock_slots):
            self.clock_menu.add(slot)
            if idx > 0:
                self._set_item_hidden(slot, True)

        cfg = self.collector.get_config()
        pill_cfg = cfg.get("pill") or {}
        self.pill_menu = rumps.MenuItem("Menu Bar Pill")
        self.pill_toggles: Dict[str, rumps.MenuItem] = {}
        for key, label in (
            ("cpu", "CPU"),
            ("gpu", "GPU"),
            ("ram", "RAM"),
            ("net", "Network"),
            ("bat", "Battery"),
            ("clock", "World Clock"),
        ):
            item = rumps.MenuItem(label, callback=self._make_pill_toggle(key))
            item.state = 1 if pill_cfg.get(key, key in ("cpu", "ram", "bat")) else 0
            self.pill_toggles[key] = item
            self.pill_menu.add(item)

        self._active_refresh_sec = float(cfg.get("refresh_sec", UI_REFRESH_INTERVAL_SEC))
        self.collector.interval = max(1.5, self._active_refresh_sec)
        self.refresh_menu = rumps.MenuItem("Refresh Rate")
        self.refresh_items: Dict[float, rumps.MenuItem] = {}
        for sec in ALLOWED_REFRESH_SECS:
            lbl = f"{sec:g}s"
            r_item = rumps.MenuItem(lbl, callback=self._make_refresh_setter(sec))
            r_item.state = 1 if round(self._active_refresh_sec, 1) == sec else 0
            self.refresh_items[sec] = r_item
            self.refresh_menu.add(r_item)

        alerts_cfg = cfg.get("alerts") or {}
        self.alerts_menu = rumps.MenuItem("Alerts")
        self.alerts_toggle = rumps.MenuItem("Enable Notifications", callback=self._on_toggle_alerts)
        self.alerts_toggle.state = 1 if alerts_cfg.get("enabled", True) else 0
        self.alerts_info = rumps.MenuItem(
            f"Thresholds: CPU ≥{alerts_cfg.get('cpu_threshold', 85)}% · "
            f"RAM ≥{alerts_cfg.get('ram_threshold', 85)}% · "
            f"Bat ≤{alerts_cfg.get('battery_low', 20)}%",
            callback=None,
        )
        self.alerts_menu.add(self.alerts_toggle)
        self.alerts_menu.add(self.alerts_info)

        self.launch_login_item = rumps.MenuItem("Launch at Login", callback=self._on_toggle_launch_login)
        self.launch_login_item.state = 1 if LAUNCH_AGENT_PLIST.exists() else 0

        self.dashboard_item = rumps.MenuItem(
            f"Open Dashboard ({BIND_HOST}:{self.port})",
            callback=self._open_dashboard,
        )
        self.logs_item = rumps.MenuItem(
            "Open Logs Folder",
            callback=self._on_open_logs,
        )
        self.about_item = rumps.MenuItem(
            f"About {APP_NAME} · {APP_VENDOR}",
            callback=self._on_about,
        )
        self.quit_item = rumps.MenuItem("Quit", callback=self._on_quit)

        self.menu = [
            self.cpu_item,
            self.load_item,
            self.gpu_item,
            self.ram_item,
            self.swap_item,
            self.disk_item,
            self.net_item,
            self.batt_item,
            self.therm_item,
            rumps.separator,
            self.proc_header,
            *self.proc_items,
            rumps.separator,
            self.bt_menu,
            self.clock_menu,
            rumps.separator,
            self.pill_menu,
            self.refresh_menu,
            self.alerts_menu,
            self.launch_login_item,
            rumps.separator,
            self.dashboard_item,
            self.logs_item,
            self.about_item,
            self.quit_item,
        ]
        self._timer = rumps.Timer(self._on_tick, self._active_refresh_sec)
        self._timer.start()
        self._attach_timer_common_modes()
        with _autorelease_pool():
            self._refresh_from_snapshot()

    def _attach_timer_common_modes(self) -> None:
        """Attach rumps NSTimer to NSRunLoopCommonModes so dropdown open stays live."""
        if NSRunLoop is None or NSRunLoopCommonModes is None:
            return
        nstimer = getattr(self._timer, "_nstimer", None)
        if nstimer is None:
            return
        try:
            NSRunLoop.mainRunLoop().addTimer_forMode_(nstimer, NSRunLoopCommonModes)
        except Exception:
            try:
                NSRunLoop.currentRunLoop().addTimer_forMode_(nstimer, NSRunLoopCommonModes)
            except Exception:
                pass

    def _set_timer_interval(self, sec: float) -> None:
        """Update Cocoa UI timer and collector cadence safely."""
        if round(sec, 1) == round(self._active_refresh_sec, 1):
            return
        self._active_refresh_sec = sec
        self.collector.interval = max(1.5, sec)
        try:
            self._timer.stop()
        except Exception:
            pass
        self._timer = rumps.Timer(self._on_tick, sec)
        self._timer.start()
        self._attach_timer_common_modes()

    @staticmethod
    def _set_item_title(item: rumps.MenuItem, text: str) -> None:
        if item.title != text:
            item.title = text

    @staticmethod
    def _set_item_hidden(item: rumps.MenuItem, hidden: bool) -> None:
        ns_item = getattr(item, "_menuitem", None)
        if ns_item is not None:
            try:
                ns_item.setHidden_(bool(hidden))
            except Exception:
                pass

    def _make_open_section(self, anchor: str) -> Any:
        def _open(_sender: Any) -> None:
            webbrowser.open(f"http://{BIND_HOST}:{self.port}/#{anchor}")

        return _open

    def _make_pill_toggle(self, key: str) -> Any:
        def _toggle(sender: rumps.MenuItem) -> None:
            new_state = not bool(sender.state)
            sender.state = 1 if new_state else 0
            self.collector.update_pill_config(key, new_state)
            self._refresh_from_snapshot()

        return _toggle

    def _make_refresh_setter(self, sec: float) -> Any:
        def _set(_sender: rumps.MenuItem) -> None:
            self.collector.update_config({"refresh_sec": sec})
            self._set_timer_interval(sec)
            for s, item in self.refresh_items.items():
                item.state = 1 if round(s, 1) == round(sec, 1) else 0

        return _set

    def _on_toggle_alerts(self, sender: rumps.MenuItem) -> None:
        new_state = not bool(sender.state)
        sender.state = 1 if new_state else 0
        self.collector.update_config({"alerts": {"enabled": new_state}})

    def _on_toggle_launch_login(self, sender: rumps.MenuItem) -> None:
        if LAUNCH_AGENT_PLIST.exists():
            uninstall_launch_agent()
            sender.state = 0
        else:
            install_launch_agent(port=self.port)
            sender.state = 1

    def _sync_config_ui(self, cfg: Dict[str, Any]) -> None:
        pill_cfg = cfg.get("pill") or {}
        for key, item in self.pill_toggles.items():
            want = 1 if pill_cfg.get(key, False) else 0
            if int(bool(item.state)) != want:
                item.state = want

        target_sec = float(cfg.get("refresh_sec", UI_REFRESH_INTERVAL_SEC))
        if round(target_sec, 1) != round(self._active_refresh_sec, 1) and target_sec in ALLOWED_REFRESH_SECS:
            self._set_timer_interval(target_sec)
        for s, item in self.refresh_items.items():
            want = 1 if round(s, 1) == round(self._active_refresh_sec, 1) else 0
            if int(bool(item.state)) != want:
                item.state = want

        alerts_cfg = cfg.get("alerts") or {}
        want_alert = 1 if alerts_cfg.get("enabled", True) else 0
        if int(bool(self.alerts_toggle.state)) != want_alert:
            self.alerts_toggle.state = want_alert
        self._set_item_title(
            self.alerts_info,
            f"Thresholds: CPU ≥{alerts_cfg.get('cpu_threshold', 85)}% · "
            f"RAM ≥{alerts_cfg.get('ram_threshold', 85)}% · "
            f"Bat ≤{alerts_cfg.get('battery_low', 20)}%",
        )

    def _format_ticker(self, snap: Dict[str, Any], cfg: Dict[str, Any]) -> str:
        pill_cfg = (cfg.get("pill") or {})
        parts: List[str] = []
        if pill_cfg.get("cpu", True):
            parts.append(f"{round(float(snap['cpu']['total_percent']))}%")
        if pill_cfg.get("gpu", False):
            gpu_pct = (snap.get("gpu") or {}).get("device_percent")
            parts.append(f"G{round(float(gpu_pct))}%" if gpu_pct is not None else "G--")
        if pill_cfg.get("ram", True):
            mem = snap["memory"]
            ram_pct = mem.get("used_pct") if mem.get("used_pct") is not None else mem.get("used_percent", 0.0)
            parts.append(f"{round(float(ram_pct))}%")
        if pill_cfg.get("net", False):
            rx_kb = float((snap.get("network") or {}).get("rx_kb_s") or 0.0)
            parts.append(f"↓{rx_kb / 1024.0:.1f}M" if rx_kb >= 1024.0 else f"↓{rx_kb:.0f}K")
        if pill_cfg.get("bat", pill_cfg.get("battery", True)):
            batt = snap["battery"]
            if batt["has_battery"] and batt["percent"] is not None:
                pw = float(batt.get("power_w") if batt.get("power_w") is not None else (batt.get("watts") or 0.0))
                parts.append(f"{round(float(batt['percent']))}% ({_fmt_signed_watts(pw, 1)})")
            else:
                parts.append("AC")
        if pill_cfg.get("clock", False):
            clocks = snap.get("clocks") or []
            if clocks:
                parts.append(str(clocks[0].get("time_24") or "--:--"))
        if not parts:
            return "" if self._has_template_icon else "◈"
        joined = " · ".join(parts)
        return joined if self._has_template_icon else f"◈ {joined}"

    def _update_slot_list(self, slots: List[rumps.MenuItem], lines: List[str], empty_label: str) -> None:
        effective = lines if lines else [empty_label]
        for idx, slot in enumerate(slots):
            if idx < len(effective):
                self._set_item_title(slot, effective[idx])
                self._set_item_hidden(slot, False)
            else:
                self._set_item_hidden(slot, True)

    def _refresh_from_snapshot(self) -> Dict[str, Any]:
        with STATE_LOCK:
            snap = dict(STATE) if STATE else None
        if not snap:
            snap = self.collector.get_snapshot()

        cfg = snap.get("config") or self.collector.get_config()
        self._sync_config_ui(cfg)

        ticker = self._format_ticker(snap, cfg)
        if self.title != ticker:
            self.title = ticker

        cpu = snap["cpu"]
        up_txt = cpu.get("uptime_text") or _format_uptime(int(snap.get("uptime_seconds") or 0))
        self._set_item_title(
            self.cpu_item,
            f"CPU: {cpu['total_percent']:.1f}% (U {cpu['user_percent']:.1f}% · S {cpu['system_percent']:.1f}%) · Up {up_txt}",
        )
        load_str = " · ".join(f"{val:.2f}" for val in cpu["load_avg"])
        self._set_item_title(
            self.load_item,
            f"Load: {load_str} · {cpu.get('process_count', 0)}p / {cpu.get('thread_count', 0)}t",
        )

        gpu = snap.get("gpu") or {}
        if gpu.get("available") and gpu.get("device_percent") is not None:
            gpu_name = str(gpu.get("name") or "GPU")[:16]
            gpu_pct = float(gpu["device_percent"])
            gpu_mem = f" · {gpu['memory_used_mb']:.0f}/{gpu['memory_alloc_mb']:.0f}M" if gpu.get("memory_used_mb") is not None and gpu.get("memory_alloc_mb") is not None else ""
            self._set_item_title(self.gpu_item, f"GPU: {gpu_name} · {gpu_pct:.0f}%{gpu_mem}")
            g_hist = sparkline((snap.get("roll_history") or {}).get("gpu_pct") or [gpu_pct], 0.0, 100.0)
            self._set_item_title(self.gpu_sub_hist, f"{g_hist}  Utilisation: {gpu_pct:.0f}%")
            ren_str = f"{gpu['renderer_percent']:.0f}%" if gpu.get("renderer_percent") is not None else "N/A"
            til_str = f"{gpu['tiler_percent']:.0f}%" if gpu.get("tiler_percent") is not None else "N/A"
            self._set_item_title(self.gpu_sub_split, f"Renderer: {ren_str} | Tiler: {til_str}")
            u_mb = f"{gpu['memory_used_mb']:.0f}" if gpu.get("memory_used_mb") is not None else "--"
            a_mb = f"{gpu['memory_alloc_mb']:.0f}" if gpu.get("memory_alloc_mb") is not None else "--"
            self._set_item_title(self.gpu_sub_mem, f"Memory Usage: {u_mb} / {a_mb} MB")
        else:
            self._set_item_title(self.gpu_item, "GPU: N/A")
            self._set_item_title(self.gpu_sub_hist, "▁▁▁▁▁▁▁▁  Utilisation: N/A")
            self._set_item_title(self.gpu_sub_split, "Renderer: N/A | Tiler: N/A")
            self._set_item_title(self.gpu_sub_mem, "Memory Usage: N/A")

        mem = snap["memory"]
        ram_pct = float(mem.get("used_pct") if mem.get("used_pct") is not None else mem.get("used_percent", 0.0))
        used_gb = float(mem.get("used_gb") if mem.get("used_gb") is not None else (mem["used"] / (1024 ** 3)))
        total_gb = mem["total"] / (1024 ** 3)
        avail_gb = float(mem.get("free_gb") if mem.get("free_gb") is not None else (mem["available"] / (1024 ** 3)))
        p_lvl = mem.get("pressure_level") or mem.get("pressure") or "Normal"
        p_pct = float(mem.get("pressure_pct") or 0.0)
        self._set_item_title(
            self.ram_item,
            f"RAM: {used_gb:.1f} / {total_gb:.1f} GB ({ram_pct:.0f}%) · Pressure: {p_lvl}",
        )
        r_hist = sparkline((snap.get("roll_history") or {}).get("ram_pct") or [ram_pct], 0.0, 100.0)
        self._set_item_title(self.ram_sub_hist, f"{r_hist}  Pressure: {p_lvl} ({p_pct:.0f}%)")
        self._set_item_title(
            self.ram_sub_used,
            f"Used: {used_gb:.2f} GB ({ram_pct:.0f}%) | Free: {avail_gb:.2f} GB",
        )
        self._set_item_title(
            self.ram_sub_split,
            f"App: {mem.get('app_gb', 0.0):.2f}G | Wired: {mem.get('wired_gb', 0.0):.2f}G | "
            f"Comp: {mem.get('compressed_gb', 0.0):.2f}G | Swap: {mem.get('swap_mb', 0.0):.0f}M",
        )
        top5_ram = snap["processes"]["by_ram"][: self.MAX_PROC_SLOTS]
        for idx, sub_p in enumerate(self.ram_sub_procs):
            if idx < len(top5_ram):
                proc = top5_ram[idx]
                self._set_item_title(sub_p, f"  {proc['name'][:26]} — {_fmt_mem_compact(proc['rss'])}")
            else:
                self._set_item_title(sub_p, "  --")
        self._set_item_title(
            self.swap_item,
            f"Swap: {_fmt_gb(mem['swap_used'])} / {_fmt_gb(mem['swap_total'])} · Free {avail_gb:.1f} GB",
        )

        disk = snap.get("disk") or {}
        vols = snap.get("volumes") or []
        vol_suffix = f" (+{len(vols) - 1} vol)" if len(vols) > 1 else ""
        self._set_item_title(
            self.disk_item,
            f"Disk /: {disk.get('used_gb', 0.0):.1f} / {disk.get('total_gb', 0.0):.1f} GB "
            f"(R {disk.get('read_mb_s', 0.0):.1f} · W {disk.get('write_mb_s', 0.0):.1f} MB/s){vol_suffix}",
        )

        net = snap.get("network") or {}
        vpn_txt = "VPN On" if net.get("vpn_active") else "VPN Off"
        rx_kb = float(net.get("rx_kb_s") or 0.0)
        tx_kb = float(net.get("tx_kb_s") or 0.0)
        rx_str = f"{rx_kb / 1024.0:.2f} MB/s" if rx_kb >= 1024.0 else f"{rx_kb:.1f} KB/s"
        tx_str = f"{tx_kb / 1024.0:.2f} MB/s" if tx_kb >= 1024.0 else f"{tx_kb:.1f} KB/s"
        self._set_item_title(
            self.net_item,
            f"Net: ↓ {rx_str} · ↑ {tx_str} · {net.get('lan_ip', 'Offline')} · {vpn_txt}",
        )
        n_hist = sparkline((snap.get("roll_history") or {}).get("net_down_kbs") or [rx_kb], 0.0)
        self._set_item_title(self.net_sub_hist, f"{n_hist}  ↓ {rx_str} · ↑ {tx_str}")
        tot_down_gb = float(net.get("session_rx_bytes") or 0) / (1024 ** 3)
        tot_up_gb = float(net.get("session_tx_bytes") or 0) / (1024 ** 3)
        self._set_item_title(
            self.net_sub_totals,
            f"Total Down: {tot_down_gb:.3f} GB | Total Up: {tot_up_gb:.3f} GB",
        )
        iface = net.get("primary_interface") or "--"
        iface_state = "UP" if net.get("lan_ip") not in (None, "", "Offline") else "DOWN"
        self._set_item_title(self.net_sub_iface, f"Interface ({iface}) · {iface_state}")
        vpn_detail = (
            f"UP ({','.join(net.get('vpn_interfaces') or [])})"
            if net.get("vpn_active")
            else "DOWN"
        )
        self._set_item_title(
            self.net_sub_ip,
            f"Local IP: {net.get('lan_ip', 'Offline')} · VPN: {vpn_detail}",
        )

        batt = snap["battery"]
        rh = snap.get("roll_history") or {}
        if not batt["has_battery"]:
            self._set_item_title(self.batt_item, "Power: AC (No Battery)")
            self._set_item_title(self.batt_sub_hist, "Desktop · AC Only")
            self._set_item_title(self.batt_sub_source, "Source: AC Power · Status: AC Only")
            self._set_item_title(self.batt_sub_cap, "Capacity: N/A")
            self._set_item_title(self.batt_sub_power, "Power: N/A | Current: N/A | Voltage: N/A")
            self._set_item_title(self.batt_sub_health, "Cycles: N/A | Temp: N/A")
            self._set_item_title(self.batt_sub_adp_1, "  Charging: No · Power: N/A")
            self._set_item_title(self.batt_sub_adp_2, "  Current: N/A · Voltage: N/A")
        else:
            pct = f"{batt['percent']:.0f}%" if batt["percent"] is not None else "--%"
            state_lbl = batt.get("status") or batt.get("state_label") or "Discharging"
            pw = float(batt.get("power_w") if batt.get("power_w") is not None else (batt.get("watts") or 0.0))
            pw_str = _fmt_signed_watts(pw, 2)
            health = batt.get("health_pct") if batt.get("health_pct") is not None else batt.get("health_percent")
            self._set_item_title(self.batt_item, f"Battery: {pct} ({_fmt_signed_watts(pw, 1)}) · {state_lbl}")

            b_hist = sparkline(rh.get("battery_pct") or [float(batt.get("percent") or 0.0)], 0.0, 100.0)
            self._set_item_title(self.batt_sub_hist, f"{b_hist}  {pct} ({state_lbl})")
            self._set_item_title(
                self.batt_sub_source,
                f"Source: {batt.get('source', 'Battery')} · Time: {batt.get('time_remaining', '--')}",
            )
            max_mah = batt.get("max_capacity_mah")
            des_mah = batt.get("design_capacity_mah")
            h_txt = f"{health:.1f}%" if health is not None else "--%"
            self._set_item_title(
                self.batt_sub_cap,
                f"Capacity: {max_mah if max_mah is not None else '--'} / {des_mah if des_mah is not None else '--'} mAh ({h_txt})",
            )
            self._set_item_title(
                self.batt_sub_power,
                f"Power: {pw_str} | Current: {batt.get('current_ma', 0)} mA | Voltage: {batt.get('voltage_v', 0.0):.2f} V",
            )
            tc = batt.get("temp_c")
            tf = batt.get("temp_f")
            temp_txt = f"{tc:.1f}°C / {tf:.1f}°F" if tc is not None and tf is not None else "N/A"
            self._set_item_title(
                self.batt_sub_health,
                f"Cycles: {batt.get('cycle_count', '--')} | Temp: {temp_txt}",
            )
            adp = batt.get("adapter") or {}
            self._set_item_title(
                self.batt_sub_adp_1,
                f"  Charging: {'Yes' if adp.get('is_charging') else 'No'} · "
                f"Power: {adp.get('power_w', 0.0):.2f} / {adp.get('watts_max', 0)} W",
            )
            self._set_item_title(
                self.batt_sub_adp_2,
                f"  Current: {adp.get('current_ma', 0)} mA · Voltage: {adp.get('voltage_v', 0.0):.2f} V",
            )

        top5_cpu = snap["processes"]["by_cpu"][: self.MAX_PROC_SLOTS]
        for idx, sub_p in enumerate(self.batt_sub_procs):
            if idx < len(top5_cpu):
                proc = top5_cpu[idx]
                self._set_item_title(sub_p, f"  {proc['name'][:26]} — {proc['cpu_percent']:.1f}%")
            else:
                self._set_item_title(sub_p, "  --")

        sensors = snap.get("sensors") or {}
        therm = sensors.get("thermal", "Nominal")
        fan = sensors.get("fan", "Fanless")
        caff = "ON" if sensors.get("caffeinate_active") else "OFF"
        self._set_item_title(self.therm_item, f"Thermal: {therm} · {fan} · Caffeinate {caff}")

        top5 = snap["processes"]["by_cpu"][: self.MAX_PROC_SLOTS]
        for idx, item in enumerate(self.proc_items):
            if idx < len(top5):
                proc = top5[idx]
                name = proc["name"][:28]
                self._set_item_title(item, f"  {name} — {proc['cpu_percent']:.1f}% · {_fmt_mem_compact(proc['rss'])}")
            else:
                self._set_item_title(item, "  --")

        bt_devices = snap.get("bluetooth") or []
        bt_lines: List[str] = []
        for dev in bt_devices[: self.MAX_BT_SLOTS]:
            pct_str = f"{dev['battery_percent']}%" if dev.get("battery_percent") is not None else "--%"
            details = dev.get("details") or {}
            if details:
                sub = " ".join(f"{k[0].upper()}:{v}%" for k, v in details.items())
                bt_lines.append(f"{dev['name']}: {pct_str} ({sub})")
            else:
                bt_lines.append(f"{dev['name']}: {pct_str}")
        self._update_slot_list(self.bt_slots, bt_lines, "No connected devices")

        clocks = snap.get("clocks") or []
        clock_lines = [f"{c['label']}: {c['time_24']} ({c['abbr']})" for c in clocks[: self.MAX_CLOCK_SLOTS]]
        self._update_slot_list(self.clock_slots, clock_lines, "No timezones")
        return snap

    def _on_tick(self, _sender: Any) -> None:
        with _autorelease_pool():
            snap = self._refresh_from_snapshot()
            if snap:
                cfg = snap.get("config") or self.collector.get_config()
                for _key, sub, msg in self.alert_manager.evaluate(snap, cfg):
                    try:
                        rumps.notification(APP_NAME, sub, msg)
                    except Exception:
                        pass

    def _open_dashboard(self, _sender: Any) -> None:
        webbrowser.open(f"http://{BIND_HOST}:{self.port}")

    def _on_open_logs(self, _sender: Any) -> None:
        LOCK_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["open", str(LOCK_DIR)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _on_about(self, _sender: Any) -> None:
        message = (
            f"Air-gapped macOS system telemetry\n"
            f"Developed by {APP_VENDOR} ({APP_VENDOR_URL})\n"
            f"Local Dashboard: http://{BIND_HOST}:{self.port}"
        )
        if rumps.alert(
            title=f"{APP_NAME} v{APP_VERSION}",
            message=message,
            ok="OK",
            cancel=f"Visit {APP_VENDOR}",
        ) == 0:
            webbrowser.open(APP_VENDOR_URL)

    def shutdown(self) -> None:
        """Stop timer, HTTP server, telemetry collector, and release flock."""
        try:
            self._timer.stop()
        except Exception:
            pass
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        self.collector.stop()
        self.guard.release()

    def _on_quit(self, _sender: Any) -> None:
        self.shutdown()
        rumps.quit_application()


def install_launch_agent(port: int = DEFAULT_PORT) -> int:
    """Write and bootstrap ~/Library/LaunchAgents/com.imono.mac-stats.plist."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    LAUNCH_AGENT_PLIST.parent.mkdir(parents=True, exist_ok=True)

    if getattr(sys, "frozen", False):
        prog_args = [sys.executable]
        work_dir = str(Path(sys.executable).resolve().parent)
    else:
        script_path = os.path.abspath(__file__)
        prog_args = [sys.executable, script_path]
        work_dir = os.path.dirname(script_path)

    if port != DEFAULT_PORT:
        prog_args.extend(["--port", str(port)])

    plist_obj = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": prog_args,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "WorkingDirectory": work_dir,
        "StandardOutPath": str(LOCK_DIR / "stdout.log"),
        "StandardErrorPath": str(LOCK_DIR / "stderr.log"),
    }
    with open(LAUNCH_AGENT_PLIST, "wb") as fh:
        plistlib.dump(plist_obj, fh)

    uid = os.getuid()
    domain = f"gui/{uid}"
    subprocess.run(["launchctl", "bootout", domain, str(LAUNCH_AGENT_PLIST)], stderr=subprocess.DEVNULL)
    res = subprocess.run(["launchctl", "bootstrap", domain, str(LAUNCH_AGENT_PLIST)], capture_output=True, text=True)
    if res.returncode != 0:
        # Fall back to legacy launchctl load if bootstrap is unavailable in context.
        subprocess.run(["launchctl", "load", "-w", str(LAUNCH_AGENT_PLIST)], check=False)
    print(f"Installed LaunchAgent: {LAUNCH_AGENT_PLIST}")
    return 0


def uninstall_launch_agent() -> int:
    """Bootout and remove ~/Library/LaunchAgents/com.imono.mac-stats.plist."""
    uid = os.getuid()
    domain = f"gui/{uid}"
    if LAUNCH_AGENT_PLIST.exists():
        subprocess.run(["launchctl", "bootout", domain, str(LAUNCH_AGENT_PLIST)], stderr=subprocess.DEVNULL)
        subprocess.run(["launchctl", "unload", "-w", str(LAUNCH_AGENT_PLIST)], stderr=subprocess.DEVNULL)
        LAUNCH_AGENT_PLIST.unlink()
        print(f"Removed LaunchAgent: {LAUNCH_AGENT_PLIST}")
    else:
        print(f"LaunchAgent not installed: {LAUNCH_AGENT_PLIST}")
    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments for mac-stats."""
    parser = argparse.ArgumentParser(prog=APP_NAME, description="Lightweight local macOS telemetry")
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"{APP_NAME} v{APP_VERSION} — developed by {APP_VENDOR} ({APP_VENDOR_URL})",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Preferred localhost port (default: 4598)")
    parser.add_argument("--once", action="store_true", help="Print one JSON snapshot and exit")
    parser.add_argument("--install-agent", action="store_true", help="Install LaunchAgent for auto-start on login")
    parser.add_argument("--uninstall-agent", action="store_true", help="Remove LaunchAgent auto-start plist")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for mac-stats."""
    args = parse_args(argv)
    if args.install_agent:
        return install_launch_agent(port=args.port)
    if args.uninstall_agent:
        return uninstall_launch_agent()

    configure_logging()
    guard = SingleInstanceGuard(LOCK_FILE)
    if not guard.acquire():
        LOGGER.info("Duplicate instance detected via %s; opening dashboard.", LOCK_FILE)
        if not args.once:
            webbrowser.open(f"http://{BIND_HOST}:{args.port}")
        return 0

    LOGGER.info(
        "Starting %s v%s (pid=%d, frozen=%s)",
        APP_NAME,
        APP_VERSION,
        os.getpid(),
        getattr(sys, "frozen", False),
    )

    collector = TelemetryCollector()
    collector.start()
    collector.wait_ready(timeout=2.5)

    if args.once:
        try:
            collector.history.record_snapshot(collector.get_snapshot(), force=True)
            print(json.dumps(collector.get_snapshot(), indent=2))
        finally:
            collector.stop()
            guard.release()
        return 0

    try:
        server = bind_local_server(collector, preferred_port=args.port)
    except OSError as exc:
        print(f"Failed to bind local server: {exc}", file=sys.stderr)
        collector.stop()
        guard.release()
        return 1

    http_thread = threading.Thread(target=server.serve_forever, name="mac-stats-http", daemon=True)
    http_thread.start()

    app = MacStatsApp(collector=collector, server=server, guard=guard)

    def _handle_sig(_signum: int, _frame: Any) -> None:
        app.shutdown()
        rumps.quit_application()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        app.run()
    finally:
        app.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
