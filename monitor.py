#!/usr/bin/env python3
"""mac-stats v0.1 — Lightweight local telemetry for macOS."""

from __future__ import annotations

import fcntl
import json
import os
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

APP_NAME = "mac-stats"
VERSION = "0.1.0"
BIND_HOST = "127.0.0.1"
BIND_PORT = 4598
COLLECT_INTERVAL_SEC = 2.0
LOCK_DIR = Path.home() / ".mac-stats"
LOCK_FILE = LOCK_DIR / "app.lock"

_VM_PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
_VM_COMPRESSED_RE = re.compile(r"Pages occupied by compressor:\s+(\d+)")
_PMSET_BATT_RE = re.compile(r"(\d+)%;\s*([^;]+)")


def _to_signed_64(value: Optional[int]) -> Optional[int]:
    """Convert an unsigned 64-bit integer from IORegistry to signed."""
    if value is None:
        return None
    if value >= (1 << 63):
        return value - (1 << 64)
    return value


def _run_cmd(args: List[str], timeout: float = 1.5) -> Optional[bytes]:
    """Run a local read-only system command safely without shell."""
    try:
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout)
    except (subprocess.SubprocessError, OSError):
        return None


def _read_compressed_bytes() -> int:
    """Read macOS compressed memory footprint from vm_stat."""
    raw = _run_cmd(["vm_stat"])
    if not raw:
        return 0
    text = raw.decode("utf-8", errors="replace")
    page_match = _VM_PAGE_SIZE_RE.search(text)
    comp_match = _VM_COMPRESSED_RE.search(text)
    if not comp_match:
        return 0
    page_size = int(page_match.group(1)) if page_match else os.sysconf("SC_PAGESIZE")
    return int(comp_match.group(1)) * page_size


def _read_ioreg_battery() -> Optional[Dict[str, Any]]:
    """Query AppleSmartBattery via ioreg plist output; returns None on desktops."""
    raw = _run_cmd(["ioreg", "-ar", "-c", "AppleSmartBattery"])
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


def _read_pmset_battery() -> Dict[str, Any]:
    """Parse power source and charging summary from pmset -g batt."""
    raw = _run_cmd(["pmset", "-g", "batt"])
    if not raw:
        return {"source": None, "state": None, "has_battery": False}
    text = raw.decode("utf-8", errors="replace")
    source = "AC" if "'AC Power'" in text else ("Battery" if "'Battery Power'" in text else None)
    has_battery = "InternalBattery" in text
    state = None
    match = _PMSET_BATT_RE.search(text)
    if match:
        state = match.group(2).strip().lower()
    return {"source": source, "state": state, "has_battery": has_battery}


def collect_cpu() -> Dict[str, Any]:
    """Collect CPU utilization, user/system split, per-core %, and load averages."""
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

    return {
        "total_percent": total,
        "user_percent": user,
        "system_percent": system,
        "idle_percent": idle,
        "per_core": per_core,
        "logical_cores": psutil.cpu_count(logical=True) or len(per_core),
        "physical_cores": psutil.cpu_count(logical=False) or len(per_core),
        "load_avg": [load_1, load_5, load_15],
    }


def collect_memory() -> Dict[str, Any]:
    """Collect honest macOS RAM (available headroom, active, wired, compressed) and Swap."""
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    compressed = _read_compressed_bytes()
    total = int(vm.total)
    available = int(vm.available)
    used_honest = max(0, total - available)
    active = int(getattr(vm, "active", 0))
    wired = int(getattr(vm, "wired", 0))
    inactive = int(getattr(vm, "inactive", 0))
    used_percent = round((used_honest / total) * 100.0, 1) if total > 0 else 0.0

    return {
        "total": total,
        "available": available,
        "used": used_honest,
        "used_percent": used_percent,
        "active": active,
        "wired": wired,
        "compressed": compressed,
        "inactive": inactive,
        "swap_used": int(swap.used),
        "swap_total": int(swap.total),
        "swap_percent": round(float(swap.percent), 1),
    }


def collect_battery() -> Dict[str, Any]:
    """Collect battery and power metrics, handling desktop Macs without a battery."""
    ps_batt = psutil.sensors_battery()
    pmset = _read_pmset_battery()
    ioreg = _read_ioreg_battery()

    if ps_batt is None and ioreg is None and not pmset["has_battery"]:
        return {
            "present": False,
            "percent": None,
            "power_source": pmset["source"] or "AC",
            "plugged_in": True,
            "charging": False,
            "charge_hold_80": False,
            "cycle_count": None,
            "health_percent": None,
            "watts": None,
            "system_watts": None,
            "adapter_watts": None,
            "state": "ac_only",
        }

    plugged_in = bool(ps_batt.power_plugged) if ps_batt is not None else (pmset["source"] == "AC")
    if ioreg and "ExternalConnected" in ioreg:
        plugged_in = bool(ioreg["ExternalConnected"])

    percent: Optional[float] = round(float(ps_batt.percent), 1) if ps_batt is not None else None
    if percent is None and ioreg and ioreg.get("CurrentCapacity") is not None:
        percent = round(float(ioreg["CurrentCapacity"]), 1)

    is_charging = bool(ioreg.get("IsCharging")) if ioreg is not None else (pmset["state"] == "charging")
    pmset_not_charging = pmset["state"] in ("not charging", "ac attached")

    charge_hold_80 = bool(
        plugged_in
        and not is_charging
        and percent is not None
        and 78.0 <= percent <= 82.0
        and (pmset_not_charging or (ioreg is not None and not ioreg.get("IsCharging", False)))
    )

    cycle_count: Optional[int] = None
    health_percent: Optional[float] = None
    watts: Optional[float] = None
    system_watts: Optional[float] = None
    adapter_watts: Optional[int] = None

    if ioreg:
        if ioreg.get("CycleCount") is not None:
            cycle_count = int(ioreg["CycleCount"])

        batt_data = ioreg.get("BatteryData") or {}
        design_cap = batt_data.get("DesignCapacity") or ioreg.get("DesignCapacity")
        full_cap = (
            batt_data.get("FullChargeCapacity")
            or ioreg.get("AppleRawMaxCapacity")
            or batt_data.get("NominalChargeCapacity")
        )
        if design_cap and full_cap and float(design_cap) > 0:
            health_percent = round(min(100.0, (float(full_cap) / float(design_cap)) * 100.0), 1)
        elif ioreg.get("MaxCapacity") is not None and float(ioreg["MaxCapacity"]) <= 100.0:
            health_percent = round(float(ioreg["MaxCapacity"]), 1)

        telemetry = ioreg.get("PowerTelemetryData") or {}
        if telemetry.get("SystemLoad") is not None:
            system_watts = round(abs(float(telemetry["SystemLoad"])) / 1000.0, 1)

        voltage_mv = ioreg.get("Voltage")
        amp_raw = ioreg.get("InstantAmperage")
        if amp_raw is None:
            amp_raw = ioreg.get("Amperage")
        amp_ma = _to_signed_64(int(amp_raw)) if amp_raw is not None else None
        if voltage_mv is not None and amp_ma is not None and amp_ma != 0:
            watts = round(abs(float(voltage_mv) * float(amp_ma)) / 1_000_000.0, 1)
        elif telemetry.get("BatteryPower") is not None:
            watts = round(abs(float(telemetry["BatteryPower"])) / 1000.0, 1)

        adapter = ioreg.get("AdapterDetails") or {}
        if plugged_in and adapter.get("Watts") is not None:
            adapter_watts = int(adapter["Watts"])

    if charge_hold_80:
        state = "hold_80"
    elif is_charging:
        state = "charging"
    elif plugged_in:
        state = "plugged"
    else:
        state = "discharging"

    return {
        "present": True,
        "percent": percent,
        "power_source": "AC" if plugged_in else "Battery",
        "plugged_in": plugged_in,
        "charging": is_charging,
        "charge_hold_80": charge_hold_80,
        "cycle_count": cycle_count,
        "health_percent": health_percent,
        "watts": watts,
        "system_watts": system_watts,
        "adapter_watts": adapter_watts,
        "state": state,
    }


def collect_top_processes(limit: int = 5) -> Dict[str, List[Dict[str, Any]]]:
    """Collect top processes by CPU and RSS without ever reading cmdline."""
    entries: List[Dict[str, Any]] = []
    # Only request pid, name, and memory_info — never cmdline.
    for proc in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            info = proc.info
            pid = int(info["pid"])
            if pid == 0:
                continue
            name = info.get("name") or f"pid-{pid}"
            mem = info.get("memory_info")
            rss = int(mem.rss) if mem is not None else 0
            cpu_pct = round(float(proc.cpu_percent(interval=None)), 1)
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

    by_cpu = sorted(entries, key=lambda p: (p["cpu_percent"], p["rss"]), reverse=True)[:limit]
    by_ram = sorted(entries, key=lambda p: (p["rss"], p["cpu_percent"]), reverse=True)[:limit]
    return {"by_cpu": by_cpu, "by_ram": by_ram}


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


class TelemetryCollector:
    """Background daemon thread collecting system metrics every 2 seconds."""

    def __init__(self, interval: float = COLLECT_INTERVAL_SEC) -> None:
        self.interval = interval
        self._lock = threading.Lock()
        self._collect_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._snapshot: Dict[str, Any] = {}

    def _prime_counters(self) -> None:
        """Prime psutil interval-less CPU counters so subsequent samples reflect deltas."""
        psutil.cpu_times_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                proc.cpu_percent(interval=None)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

    def collect_once(self) -> Dict[str, Any]:
        """Collect one complete telemetry snapshot and update thread-safe cache."""
        with self._collect_lock:
            procs = collect_top_processes(limit=5)
            snapshot = {
                "app": APP_NAME,
                "version": VERSION,
                "timestamp": time.time(),
                "cpu": collect_cpu(),
                "memory": collect_memory(),
                "battery": collect_battery(),
                "processes": procs,
            }
            with self._lock:
                self._snapshot = snapshot
            self._ready_event.set()
            return snapshot

    def wait_ready(self, timeout: float = 2.0) -> bool:
        """Wait for the first background sample to finish."""
        return self._ready_event.wait(timeout=timeout)

    def get_snapshot(self) -> Dict[str, Any]:
        """Return the latest collected telemetry snapshot."""
        with self._lock:
            if self._snapshot:
                return dict(self._snapshot)
        return self.collect_once()

    def _run_loop(self) -> None:
        """Poll telemetry in a non-blocking 2s loop until stopped."""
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

    def start(self) -> None:
        """Start the background telemetry collector thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="mac-stats-collector", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Signal the collector thread to stop and wait briefly."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)


def main() -> int:
    """Entry point for mac-stats."""
    guard = SingleInstanceGuard()
    if not guard.acquire():
        print("mac-stats is already running.", file=sys.stderr)
        return 1

    collector = TelemetryCollector()
    collector.start()

    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        collector.wait_ready(timeout=2.5)
        if "--once" in sys.argv:
            print(json.dumps(collector.get_snapshot(), indent=2))
            return 0
        while not stop_event.wait(1.0):
            pass
    finally:
        collector.stop()
        guard.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
