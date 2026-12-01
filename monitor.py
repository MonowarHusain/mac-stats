#!/usr/bin/env python3
"""mac-stats v1.0 — Lightweight local telemetry for macOS."""

from __future__ import annotations

import fcntl
import json
import os
import plistlib
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psutil
import rumps

APP_NAME = "mac-stats"
VERSION = "1.0.0"
BIND_HOST = "127.0.0.1"
BIND_PORT = 4598
ALLOWED_HOSTS = {f"{BIND_HOST}:{BIND_PORT}", f"localhost:{BIND_PORT}"}
FAST_INTERVAL_SEC = 2.0
MEDIUM_INTERVAL_SEC = 10.0
SLOW_INTERVAL_SEC = 60.0
SPIKE_GUARD_MAX_DT_SEC = 10.0
MIN_DT_SEC = 0.5
LOCK_DIR = Path.home() / ".mac-stats"
LOCK_FILE = LOCK_DIR / "app.lock"
CONFIG_FILE = LOCK_DIR / "config.json"
DEFAULT_TIMEZONES = ["Asia/Dhaka", "America/New_York", "Europe/London", "UTC"]
THERMAL_LABELS = {0: "Nominal", 1: "Fair", 2: "Serious", 3: "Critical"}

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
            "has_battery": False,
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
        "has_battery": True,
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


def collect_disk_raw() -> Dict[str, Any]:
    """Collect root APFS volume capacity and cumulative disk I/O byte counters."""
    usage = psutil.disk_usage("/")
    total = int(usage.total)
    free = int(usage.free)
    used = max(0, total - free)
    io_counters = psutil.disk_io_counters()
    read_bytes = int(io_counters.read_bytes) if io_counters else 0
    write_bytes = int(io_counters.write_bytes) if io_counters else 0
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
    }


def collect_network_raw() -> Dict[str, Any]:
    """Collect physical en* counters, local LAN IP, and active utun* VPN status."""
    per_nic = psutil.net_io_counters(pernic=True) or {}
    if_stats = psutil.net_if_stats() or {}
    if_addrs = psutil.net_if_addrs() or {}

    bytes_sent = 0
    bytes_recv = 0
    active_en: List[str] = []
    lan_ip: Optional[str] = None

    for nic, counters in per_nic.items():
        if not nic.startswith("en"):
            continue
        bytes_sent += int(counters.bytes_sent)
        bytes_recv += int(counters.bytes_recv)
        stats = if_stats.get(nic)
        if stats and stats.isup:
            active_en.append(nic)

    # Prefer en0 for primary LAN IPv4, falling back to any active en* interface.
    ordered_en = sorted(active_en, key=lambda n: (0 if n == "en0" else 1, n))
    for nic in ordered_en:
        for addr in if_addrs.get(nic, []):
            if addr.family == socket.AF_INET and addr.address and not addr.address.startswith("127."):
                lan_ip = addr.address
                break
        if lan_ip:
            break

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
        "lan_ip": lan_ip or "Offline",
        "interfaces": sorted(active_en),
        "vpn_active": bool(vpn_ifaces),
        "vpn_interfaces": sorted(vpn_ifaces),
    }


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
        "pill": {
            "cpu": True,
            "ram": True,
            "battery": True,
            "gpu": False,
        },
    }


def load_config(config_path: Path = CONFIG_FILE) -> Dict[str, Any]:
    """Load config from ~/.mac-stats/config.json, merging defaults defensively."""
    cfg = default_config()
    try:
        if config_path.exists():
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                tzs = raw.get("timezones")
                if isinstance(tzs, list) and all(isinstance(t, str) and t.strip() for t in tzs):
                    cfg["timezones"] = [t.strip() for t in tzs[:8]]
                pill = raw.get("pill")
                if isinstance(pill, dict):
                    for key in ("cpu", "ram", "battery", "gpu"):
                        if isinstance(pill.get(key), bool):
                            cfg["pill"][key] = pill[key]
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


def collect_gpu() -> Dict[str, Any]:
    """Collect Apple Silicon GPU utilization & memory via IOAccelerator, with fallback."""
    raw = _run_cmd(["ioreg", "-ar", "-d", "1", "-w", "0", "-c", "IOAccelerator"], timeout=2.0)
    if not raw or not raw.strip():
        return {
            "available": False,
            "name": "N/A",
            "device_percent": None,
            "renderer_percent": None,
            "tiler_percent": None,
            "memory_used_bytes": None,
            "memory_alloc_bytes": None,
            "memory_used_mb": None,
        }
    try:
        entries = plistlib.loads(raw)
    except Exception:
        entries = []

    if not isinstance(entries, list) or not entries:
        return {
            "available": False,
            "name": "N/A",
            "device_percent": None,
            "renderer_percent": None,
            "tiler_percent": None,
            "memory_used_bytes": None,
            "memory_alloc_bytes": None,
            "memory_used_mb": None,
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

    gpu_name = chosen.get("model") or chosen.get("IOClass") or "Apple GPU"
    if isinstance(gpu_name, bytes):
        gpu_name = gpu_name.decode("utf-8", errors="replace").rstrip("\x00")

    available = device_pct is not None or renderer_pct is not None or used_bytes is not None
    return {
        "available": available,
        "name": str(gpu_name),
        "device_percent": round(device_pct, 1) if device_pct is not None else None,
        "renderer_percent": round(renderer_pct, 1) if renderer_pct is not None else None,
        "tiler_percent": round(tiler_pct, 1) if tiler_pct is not None else None,
        "memory_used_bytes": int(used_bytes) if used_bytes is not None else None,
        "memory_alloc_bytes": int(alloc_bytes) if alloc_bytes is not None else None,
        "memory_used_mb": round(used_bytes / (1024 ** 2), 1) if used_bytes is not None else None,
    }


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


class TelemetryCollector:
    """Multi-tier background daemon collecting fast (2s), medium (10s), and slow (60s) telemetry."""

    def __init__(
        self,
        interval: float = FAST_INTERVAL_SEC,
        medium_interval: float = MEDIUM_INTERVAL_SEC,
        slow_interval: float = SLOW_INTERVAL_SEC,
    ) -> None:
        self.interval = interval
        self.medium_interval = medium_interval
        self.slow_interval = slow_interval
        self._lock = threading.Lock()
        self._collect_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._medium_refresh_event = threading.Event()
        self._slow_refresh_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._medium_thread: Optional[threading.Thread] = None
        self._slow_thread: Optional[threading.Thread] = None
        self._snapshot: Dict[str, Any] = {}
        self._config: Dict[str, Any] = load_config()
        self._medium_data: Dict[str, Any] = {
            "gpu": {
                "available": False,
                "name": "N/A",
                "device_percent": None,
                "renderer_percent": None,
                "tiler_percent": None,
                "memory_used_bytes": None,
                "memory_alloc_bytes": None,
                "memory_used_mb": None,
            },
            "sensors": {
                "thermal": "Nominal",
                "thermal_level": 0,
                "caffeinate_active": False,
                "prevent_idle_sleep": False,
                "assertion_count": 0,
                "assertions": [],
            },
        }
        self._slow_data: Dict[str, Any] = {
            "ports": [],
            "bluetooth": [],
            "clocks": collect_world_clocks(self._config.get("timezones")),
        }

        self._last_io_mono: Optional[float] = None
        self._last_disk_rw: Optional[Tuple[int, int]] = None
        self._last_net_io: Optional[Tuple[int, int]] = None
        self._net_session_base: Optional[Tuple[int, int]] = None

    def _prime_counters(self) -> None:
        """Prime psutil interval-less CPU counters and I/O baselines on worker thread."""
        psutil.cpu_times_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                proc.cpu_percent(interval=None)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        disk_raw = collect_disk_raw()
        net_raw = collect_network_raw()
        self._last_io_mono = time.monotonic()
        self._last_disk_rw = (disk_raw["read_bytes"], disk_raw["write_bytes"])
        self._last_net_io = (net_raw["bytes_sent"], net_raw["bytes_recv"])
        self._net_session_base = self._last_net_io

    def _compute_disk_and_net(self) -> Tuple[Dict[str, Any], Dict[str, Any], bool]:
        """Compute disk and network rates with sleep/wake spike guard."""
        now_mono = time.monotonic()
        disk_raw = collect_disk_raw()
        net_raw = collect_network_raw()

        curr_disk = (disk_raw["read_bytes"], disk_raw["write_bytes"])
        curr_net = (net_raw["bytes_sent"], net_raw["bytes_recv"])
        if self._net_session_base is None:
            self._net_session_base = curr_net

        spike_guarded = False
        read_mb_s = 0.0
        write_mb_s = 0.0
        tx_kb_s = 0.0
        rx_kb_s = 0.0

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

        self._last_io_mono = now_mono
        self._last_disk_rw = curr_disk
        self._last_net_io = curr_net

        disk_out = {
            **disk_raw,
            "read_mb_s": read_mb_s,
            "write_mb_s": write_mb_s,
        }
        session_tx = max(0, curr_net[0] - self._net_session_base[0])
        session_rx = max(0, curr_net[1] - self._net_session_base[1])
        net_out = {
            "lan_ip": net_raw["lan_ip"],
            "interfaces": net_raw["interfaces"],
            "vpn_active": net_raw["vpn_active"],
            "vpn_interfaces": net_raw["vpn_interfaces"],
            "tx_kb_s": tx_kb_s,
            "rx_kb_s": rx_kb_s,
            "tx_mb_s": round(tx_kb_s / 1024.0, 2),
            "rx_mb_s": round(rx_kb_s / 1024.0, 2),
            "session_tx_bytes": session_tx,
            "session_rx_bytes": session_rx,
        }
        return disk_out, net_out, spike_guarded

    def collect_medium_once(self) -> Dict[str, Any]:
        """Run medium (10s) collectors: GPU and thermal/sleep assertions."""
        medium_payload = {
            "gpu": collect_gpu(),
            "sensors": collect_thermal_and_assertions(),
            "medium_updated_at": time.time(),
        }
        with self._lock:
            self._medium_data = medium_payload
            if self._snapshot:
                self._snapshot = {**self._snapshot, **medium_payload}
        return medium_payload

    def collect_slow_once(self) -> Dict[str, Any]:
        """Run slow (60s) collectors: listening ports, Bluetooth, and world clock config."""
        cfg = load_config()
        ports = collect_listening_ports()
        bluetooth = collect_bluetooth_devices()
        clocks = collect_world_clocks(cfg.get("timezones"))
        slow_payload = {
            "ports": ports,
            "bluetooth": bluetooth,
            "clocks": clocks,
            "slow_updated_at": time.time(),
        }
        with self._lock:
            self._config = cfg
            self._slow_data = slow_payload
            if self._snapshot:
                self._snapshot = {**self._snapshot, **slow_payload}
        return slow_payload

    def trigger_slow_refresh(self) -> None:
        """Wake medium and slow worker threads immediately for on-demand refresh."""
        self._medium_refresh_event.set()
        self._slow_refresh_event.set()

    def collect_once(self) -> Dict[str, Any]:
        """Collect one complete fast telemetry snapshot and merge medium/slow caches."""
        with self._collect_lock:
            procs = collect_top_processes(limit=5)
            disk_data, net_data, spike_guarded = self._compute_disk_and_net()
            with self._lock:
                medium_copy = dict(self._medium_data)
                slow_copy = dict(self._slow_data)
                tzs = list(self._config.get("timezones") or DEFAULT_TIMEZONES)
            slow_copy["clocks"] = collect_world_clocks(tzs)
            snapshot = {
                "app": APP_NAME,
                "version": VERSION,
                "timestamp": time.time(),
                "uptime_seconds": collect_uptime_seconds(),
                "spike_guarded": spike_guarded,
                "cpu": collect_cpu(),
                "memory": collect_memory(),
                "battery": collect_battery(),
                "disk": disk_data,
                "network": net_data,
                "processes": procs,
                **medium_copy,
                **slow_copy,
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
        """Poll medium telemetry (GPU, thermal, assertions) every 10s or on refresh."""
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
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>mac-stats · Local Telemetry</title>
  <style>
    :root {
      --bg: #0b0f14;
      --card: #11161d;
      --border: #1e293b;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --dim: #64748b;
      --cyan: #38bdf8;
      --green: #10b981;
      --amber: #f59e0b;
      --rose: #f43f5e;
      --violet: #818cf8;
      --track: #18202c;
    }
    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      box-shadow: none !important;
      text-shadow: none !important;
    }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", system-ui, sans-serif;
      font-size: 13px;
      line-height: 1.45;
      font-variant-numeric: tabular-nums;
      -webkit-font-smoothing: antialiased;
      padding: 20px;
    }
    .mono {
      font-family: "SF Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, monospace;
      font-variant-numeric: tabular-nums;
    }
    .shell {
      max-width: 1120px;
      margin: 0 auto;
    }
    .topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 12px 16px;
      margin-bottom: 14px;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 600;
      letter-spacing: -0.01em;
    }
    .brand-mark {
      color: var(--cyan);
      font-size: 14px;
    }
    .tag {
      font-size: 11px;
      color: var(--muted);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 2px 7px;
      background: var(--bg);
    }
    .status-row {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 12px;
      color: var(--muted);
    }
    .status-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      border: 1px solid var(--border);
      background: var(--bg);
      border-radius: 4px;
      padding: 2px 8px;
      font-size: 11px;
      font-weight: 600;
      color: var(--green);
    }
    .status-pill.offline {
      color: var(--rose);
    }
    .dot {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: currentColor;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 14px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 16px;
    }
    .col-4 { grid-column: span 4; }
    .col-6 { grid-column: span 6; }
    .col-12 { grid-column: span 12; }
    @media (max-width: 920px) {
      .col-4, .col-6 { grid-column: span 12; }
    }
    .card-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 12px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border);
    }
    .card-title {
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
    }
    .card-sub {
      font-size: 11px;
      color: var(--dim);
    }
    .kpi {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 12px;
    }
    .kpi-value {
      font-size: 28px;
      font-weight: 600;
      letter-spacing: -0.02em;
      line-height: 1.1;
    }
    .kpi-meta {
      font-size: 12px;
      color: var(--muted);
      text-align: right;
    }
    .bar-track {
      width: 100%;
      height: 10px;
      background: var(--track);
      border: 1px solid var(--border);
      border-radius: 3px;
      overflow: hidden;
      display: flex;
      margin-bottom: 12px;
    }
    .seg {
      height: 100%;
      transition: width 180ms linear;
    }
    .seg-user { background: var(--cyan); }
    .seg-sys { background: var(--amber); }
    .seg-active { background: var(--cyan); }
    .seg-wired { background: var(--amber); }
    .seg-comp { background: var(--violet); }
    .seg-swap { background: var(--rose); }
    .seg-batt { background: var(--green); }
    .kv-list {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px 12px;
    }
    .kv {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 6px 8px;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 4px;
    }
    .kv-label {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      color: var(--muted);
      font-size: 12px;
    }
    .swatch {
      width: 7px;
      height: 7px;
      border-radius: 2px;
      display: inline-block;
      flex-shrink: 0;
    }
    .kv-val {
      font-size: 12px;
      font-weight: 600;
      color: var(--text);
    }
    .core-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(64px, 1fr));
      gap: 8px;
      margin-top: 12px;
    }
    .core-cell {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 6px 7px;
    }
    .core-head {
      display: flex;
      justify-content: space-between;
      font-size: 11px;
      color: var(--muted);
      margin-bottom: 4px;
    }
    .core-bar {
      height: 4px;
      background: var(--track);
      border-radius: 2px;
      overflow: hidden;
    }
    .core-fill {
      height: 100%;
      background: var(--cyan);
      transition: width 180ms linear;
    }
    .swap-row {
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
    }
    .swap-head {
      display: flex;
      justify-content: space-between;
      font-size: 12px;
      color: var(--muted);
      margin-bottom: 6px;
    }
    .badge {
      display: inline-block;
      font-size: 11px;
      font-weight: 600;
      padding: 2px 7px;
      border-radius: 4px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--muted);
    }
    .badge-hold { color: var(--amber); border-color: #453211; }
    .badge-chg { color: var(--cyan); border-color: #16374b; }
    .badge-ok { color: var(--green); border-color: #123c2f; }
    .proc-controls {
      display: flex;
      gap: 6px;
    }
    .btn {
      background: var(--bg);
      color: var(--muted);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 3px 9px;
      font-size: 11px;
      font-weight: 600;
      cursor: pointer;
    }
    .btn.active {
      color: var(--text);
      border-color: var(--cyan);
    }
    table {
      width: 100%;
      border-collapse: collapse;
    }
    th, td {
      text-align: left;
      padding: 8px 10px;
      border-bottom: 1px solid var(--border);
    }
    th {
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--dim);
    }
    td.num, th.num {
      text-align: right;
    }
    tbody tr:last-child td {
      border-bottom: none;
    }
    .proc-name {
      max-width: 460px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  </style>
</head>
<body>
  <div class="shell">
    <header class="topbar">
      <div class="brand">
        <span class="brand-mark">◈</span>
        <span>mac-stats</span>
        <span class="tag mono" id="app-version">v0.1.0</span>
        <span class="tag mono">127.0.0.1:4598</span>
      </div>
      <div class="status-row">
        <span class="status-pill mono" id="conn-pill"><span class="dot"></span><span id="conn-label">LIVE · 2s</span></span>
        <span class="mono" id="updated-at">--:--:--</span>
      </div>
    </header>

    <main class="grid">
      <section class="card col-4">
        <div class="card-head">
          <span class="card-title">CPU</span>
          <span class="card-sub mono" id="cpu-cores">-- cores</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="cpu-total">--%</div>
          <div class="kpi-meta mono" id="cpu-load">Load -- · -- · --</div>
        </div>
        <div class="bar-track" aria-label="CPU user/system split">
          <div class="seg seg-user" id="bar-cpu-user" style="width:0%"></div>
          <div class="seg seg-sys" id="bar-cpu-sys" style="width:0%"></div>
        </div>
        <div class="kv-list">
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--cyan)"></span>User</span>
            <span class="kv-val mono" id="cpu-user">--%</span>
          </div>
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--amber)"></span>System</span>
            <span class="kv-val mono" id="cpu-sys">--%</span>
          </div>
        </div>
        <div class="core-grid" id="core-grid"></div>
      </section>

      <section class="card col-4">
        <div class="card-head">
          <span class="card-title">Memory &amp; Swap</span>
          <span class="card-sub mono" id="mem-total">--G total</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="mem-used">--G</div>
          <div class="kpi-meta mono" id="mem-avail">--G available</div>
        </div>
        <div class="bar-track" aria-label="Memory allocation breakdown">
          <div class="seg seg-active" id="bar-mem-active" style="width:0%"></div>
          <div class="seg seg-wired" id="bar-mem-wired" style="width:0%"></div>
          <div class="seg seg-comp" id="bar-mem-comp" style="width:0%"></div>
        </div>
        <div class="kv-list">
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--cyan)"></span>Active</span>
            <span class="kv-val mono" id="mem-active">--G</span>
          </div>
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--amber)"></span>Wired</span>
            <span class="kv-val mono" id="mem-wired">--G</span>
          </div>
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--violet)"></span>Compressed</span>
            <span class="kv-val mono" id="mem-comp">--G</span>
          </div>
          <div class="kv">
            <span class="kv-label"><span class="swatch" style="background:var(--green)"></span>Available</span>
            <span class="kv-val mono" id="mem-headroom">--G</span>
          </div>
        </div>
        <div class="swap-row">
          <div class="swap-head">
            <span>Swap</span>
            <span class="mono" id="swap-text">-- / --</span>
          </div>
          <div class="bar-track" style="margin-bottom:0">
            <div class="seg seg-swap" id="bar-swap" style="width:0%"></div>
          </div>
        </div>
      </section>

      <section class="card col-4">
        <div class="card-head">
          <span class="card-title">Battery &amp; Power</span>
          <span class="badge mono" id="batt-badge">--</span>
        </div>
        <div class="kpi">
          <div class="kpi-value mono" id="batt-pct">--%</div>
          <div class="kpi-meta mono" id="batt-source">--</div>
        </div>
        <div class="bar-track" aria-label="Battery charge level">
          <div class="seg seg-batt" id="bar-batt" style="width:0%"></div>
        </div>
        <div class="kv-list">
          <div class="kv">
            <span class="kv-label">Health</span>
            <span class="kv-val mono" id="batt-health">--</span>
          </div>
          <div class="kv">
            <span class="kv-label">Cycles</span>
            <span class="kv-val mono" id="batt-cycles">--</span>
          </div>
          <div class="kv">
            <span class="kv-label">Battery Flow</span>
            <span class="kv-val mono" id="batt-watts">--</span>
          </div>
          <div class="kv">
            <span class="kv-label">System / AC</span>
            <span class="kv-val mono" id="batt-sys-watts">--</span>
          </div>
        </div>
      </section>

      <section class="card col-12">
        <div class="card-head">
          <span class="card-title">Top Processes</span>
          <div class="proc-controls">
            <button type="button" class="btn active" id="btn-sort-cpu">By CPU</button>
            <button type="button" class="btn" id="btn-sort-ram">By RAM</button>
          </div>
        </div>
        <table>
          <thead>
            <tr>
              <th>PID</th>
              <th>Name</th>
              <th class="num">CPU %</th>
              <th class="num">RSS</th>
            </tr>
          </thead>
          <tbody id="proc-tbody"></tbody>
        </table>
      </section>
    </main>
  </div>

  <script>
    (function () {
      "use strict";
      var sortMode = "by_cpu";
      var lastData = null;

      var el = function (id) { return document.getElementById(id); };
      var fmtGiB = function (bytes) { return (bytes / 1073741824).toFixed(1) + "G"; };
      var fmtMem = function (bytes) {
        var mb = bytes / 1048576;
        return mb >= 1024 ? (mb / 1024).toFixed(2) + "G" : Math.round(mb) + "M";
      };
      var clampPct = function (v) { return Math.max(0, Math.min(100, Number(v) || 0)); };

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

      function renderCores(perCore) {
        var grid = el("core-grid");
        while (grid.firstChild) grid.removeChild(grid.firstChild);
        for (var i = 0; i < perCore.length; i++) {
          var pct = clampPct(perCore[i]);
          var cell = document.createElement("div");
          cell.className = "core-cell";

          var head = document.createElement("div");
          head.className = "core-head mono";

          var lbl = document.createElement("span");
          lbl.textContent = "C" + i;
          var val = document.createElement("span");
          val.textContent = pct.toFixed(0) + "%";
          head.appendChild(lbl);
          head.appendChild(val);

          var bar = document.createElement("div");
          bar.className = "core-bar";
          var fill = document.createElement("div");
          fill.className = "core-fill";
          fill.style.width = pct.toFixed(1) + "%";
          bar.appendChild(fill);

          cell.appendChild(head);
          cell.appendChild(bar);
          grid.appendChild(cell);
        }
      }

      function renderProcesses(procs) {
        var tbody = el("proc-tbody");
        while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
        var list = (procs && procs[sortMode]) ? procs[sortMode] : [];
        if (!list.length) {
          var emptyRow = document.createElement("tr");
          var emptyCell = document.createElement("td");
          emptyCell.colSpan = 4;
          emptyCell.textContent = "No process data available";
          emptyRow.appendChild(emptyCell);
          tbody.appendChild(emptyRow);
          return;
        }
        for (var i = 0; i < list.length; i++) {
          var p = list[i];
          var tr = document.createElement("tr");

          var tdPid = document.createElement("td");
          tdPid.className = "mono";
          tdPid.textContent = String(p.pid);

          var tdName = document.createElement("td");
          tdName.className = "proc-name";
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
        }
      }

      function render(data) {
        lastData = data;
        el("app-version").textContent = "v" + String(data.version || "0.1.0");
        el("updated-at").textContent = new Date((data.timestamp || 0) * 1000).toLocaleTimeString();

        var cpu = data.cpu || {};
        el("cpu-cores").textContent = String(cpu.logical_cores || 0) + "L / " + String(cpu.physical_cores || 0) + "P";
        el("cpu-total").textContent = Number(cpu.total_percent || 0).toFixed(1) + "%";
        var load = cpu.load_avg || [0, 0, 0];
        el("cpu-load").textContent = "Load " + load.map(function (x) { return Number(x).toFixed(2); }).join(" · ");
        el("cpu-user").textContent = Number(cpu.user_percent || 0).toFixed(1) + "%";
        el("cpu-sys").textContent = Number(cpu.system_percent || 0).toFixed(1) + "%";
        el("bar-cpu-user").style.width = clampPct(cpu.user_percent).toFixed(1) + "%";
        el("bar-cpu-sys").style.width = clampPct(cpu.system_percent).toFixed(1) + "%";
        renderCores(cpu.per_core || []);

        var mem = data.memory || {};
        var totalMem = Math.max(1, Number(mem.total || 1));
        el("mem-total").textContent = fmtGiB(totalMem) + " total";
        el("mem-used").textContent = fmtGiB(mem.used || 0) + " (" + Number(mem.used_percent || 0).toFixed(0) + "%)";
        el("mem-avail").textContent = fmtGiB(mem.available || 0) + " free headroom";
        el("mem-active").textContent = fmtGiB(mem.active || 0);
        el("mem-wired").textContent = fmtGiB(mem.wired || 0);
        el("mem-comp").textContent = fmtGiB(mem.compressed || 0);
        el("mem-headroom").textContent = fmtGiB(mem.available || 0);

        var actPct = clampPct(((mem.active || 0) / totalMem) * 100);
        var wirePct = clampPct(((mem.wired || 0) / totalMem) * 100);
        var compPct = clampPct(Math.min(100 - actPct - wirePct, ((mem.compressed || 0) / totalMem) * 100));
        el("bar-mem-active").style.width = actPct.toFixed(1) + "%";
        el("bar-mem-wired").style.width = wirePct.toFixed(1) + "%";
        el("bar-mem-comp").style.width = compPct.toFixed(1) + "%";

        var swapUsed = Number(mem.swap_used || 0);
        var swapTotal = Number(mem.swap_total || 0);
        el("swap-text").textContent = fmtGiB(swapUsed) + " / " + fmtGiB(swapTotal) + " (" + Number(mem.swap_percent || 0).toFixed(0) + "%)";
        el("bar-swap").style.width = clampPct(mem.swap_percent).toFixed(1) + "%";

        var batt = data.battery || {};
        var badge = el("batt-badge");
        badge.className = "badge mono";
        if (!batt.present) {
          el("batt-pct").textContent = "AC";
          el("batt-source").textContent = "Desktop · No Battery";
          el("bar-batt").style.width = "100%";
          badge.textContent = "AC POWER";
          badge.classList.add("badge-ok");
          el("batt-health").textContent = "N/A";
          el("batt-cycles").textContent = "N/A";
          el("batt-watts").textContent = "N/A";
          el("batt-sys-watts").textContent = "AC Only";
        } else {
          var bPct = clampPct(batt.percent);
          el("batt-pct").textContent = bPct.toFixed(0) + "%";
          el("batt-source").textContent = (batt.power_source || "Battery") + " Power";
          el("bar-batt").style.width = bPct.toFixed(1) + "%";

          if (batt.charge_hold_80) {
            badge.textContent = "80% HOLD";
            badge.classList.add("badge-hold");
          } else if (batt.charging) {
            badge.textContent = "CHARGING";
            badge.classList.add("badge-chg");
          } else if (batt.plugged_in) {
            badge.textContent = "AC ATTACHED";
            badge.classList.add("badge-ok");
          } else {
            badge.textContent = "DISCHARGING";
          }

          el("batt-health").textContent = batt.health_percent != null ? Number(batt.health_percent).toFixed(1) + "%" : "--";
          el("batt-cycles").textContent = batt.cycle_count != null ? String(batt.cycle_count) : "--";
          el("batt-watts").textContent = batt.watts != null ? Number(batt.watts).toFixed(1) + "W" : "--";
          var sysW = batt.system_watts != null ? Number(batt.system_watts).toFixed(1) + "W" : "--";
          var adpW = batt.adapter_watts != null ? String(batt.adapter_watts) + "W AC" : (batt.power_source || "--");
          el("batt-sys-watts").textContent = sysW + " · " + adpW;
        }

        renderProcesses(data.processes);
      }

      function poll() {
        fetch("/api/stats", { cache: "no-store" })
          .then(function (resp) {
            if (!resp.ok) throw new Error("HTTP " + resp.status);
            return resp.json();
          })
          .then(function (data) {
            el("conn-pill").classList.remove("offline");
            el("conn-label").textContent = "LIVE · 2s";
            render(data);
          })
          .catch(function () {
            el("conn-pill").classList.add("offline");
            el("conn-label").textContent = "OFFLINE";
          });
      }

      poll();
      setInterval(poll, 2000);
    })();
  </script>
</body>
</html>
"""


class LocalStatsServer(ThreadingHTTPServer):
    """Hardened localhost-only HTTP server carrying a reference to TelemetryCollector."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple, RequestHandlerClass: Any, collector: TelemetryCollector) -> None:
        self.collector = collector
        super().__init__(server_address, RequestHandlerClass)


class StatsRequestHandler(BaseHTTPRequestHandler):
    """Serve hardened local dashboard and /api/stats JSON with Host validation."""

    server: LocalStatsServer

    def log_message(self, format: str, *args: Any) -> None:
        """Silence default BaseHTTPRequestHandler stderr logging."""
        return

    def _is_valid_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host in ALLOWED_HOSTS

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'",
        )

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


class MacStatsApp(rumps.App):
    """Notch-safe macOS menu bar widget powered by rumps."""

    def __init__(
        self,
        collector: TelemetryCollector,
        server: LocalStatsServer,
        guard: SingleInstanceGuard,
    ) -> None:
        super().__init__(APP_NAME, title="◈ --% · --G · --", quit_button=None)
        self.collector = collector
        self.server = server
        self.guard = guard

        self.cpu_item = rumps.MenuItem("CPU: --%", callback=None)
        self.load_item = rumps.MenuItem("Load: -- · -- · --", callback=None)
        self.ram_item = rumps.MenuItem("RAM: --G / --G (--G avail)", callback=None)
        self.swap_item = rumps.MenuItem("Swap: --G / --G", callback=None)
        self.batt_item = rumps.MenuItem("Battery: --", callback=None)
        self.proc_header = rumps.MenuItem("Top Processes", callback=None)
        self.proc_items = [rumps.MenuItem("  --", callback=None) for _ in range(3)]
        self.dashboard_item = rumps.MenuItem(
            f"Open Dashboard ({BIND_HOST}:{BIND_PORT})",
            callback=self._open_dashboard,
        )
        self.quit_item = rumps.MenuItem("Quit", callback=self._on_quit)

        self.menu = [
            self.cpu_item,
            self.load_item,
            self.ram_item,
            self.swap_item,
            self.batt_item,
            rumps.separator,
            self.proc_header,
            *self.proc_items,
            rumps.separator,
            self.dashboard_item,
            self.quit_item,
        ]
        self._timer = rumps.Timer(self._on_tick, FAST_INTERVAL_SEC)
        self._timer.start()
        self._refresh_from_snapshot()

    def _format_ticker(self, snap: Dict[str, Any]) -> str:
        cpu_pct = round(float(snap["cpu"]["total_percent"]))
        used_gb = _fmt_gb(int(snap["memory"]["used"]))
        batt = snap["battery"]
        if batt["present"] and batt["percent"] is not None:
            batt_txt = f"{round(float(batt['percent']))}%"
        else:
            batt_txt = "AC"
        return f"◈ {cpu_pct}% · {used_gb} · {batt_txt}"

    def _refresh_from_snapshot(self) -> None:
        snap = self.collector.get_snapshot()
        self.title = self._format_ticker(snap)

        cpu = snap["cpu"]
        self.cpu_item.title = (
            f"CPU: {cpu['total_percent']:.1f}% "
            f"(User {cpu['user_percent']:.1f}% · Sys {cpu['system_percent']:.1f}%)"
        )
        load_str = " · ".join(f"{val:.2f}" for val in cpu["load_avg"])
        self.load_item.title = f"Load: {load_str}"

        mem = snap["memory"]
        self.ram_item.title = (
            f"RAM: {_fmt_gb(mem['used'])} / {_fmt_gb(mem['total'])} "
            f"({_fmt_gb(mem['available'])} avail)"
        )
        self.swap_item.title = f"Swap: {_fmt_gb(mem['swap_used'])} / {_fmt_gb(mem['swap_total'])}"

        batt = snap["battery"]
        if not batt["present"]:
            self.batt_item.title = "Power: AC (No Battery)"
        else:
            pct = f"{batt['percent']:.0f}%" if batt["percent"] is not None else "--%"
            if batt["charge_hold_80"]:
                state_lbl = "80% Hold"
            elif batt["charging"]:
                state_lbl = "Charging"
            elif batt["plugged_in"]:
                state_lbl = "AC Attached"
            else:
                state_lbl = "Battery"
            extra = []
            if batt["health_percent"] is not None:
                extra.append(f"Health {batt['health_percent']:.0f}%")
            if batt["cycle_count"] is not None:
                extra.append(f"{batt['cycle_count']} cycles")
            suffix = f" · {' · '.join(extra)}" if extra else ""
            self.batt_item.title = f"Battery: {pct} ({state_lbl}){suffix}"

        top3 = snap["processes"]["by_cpu"][:3]
        for idx, item in enumerate(self.proc_items):
            if idx < len(top3):
                proc = top3[idx]
                name = proc["name"][:28]
                item.title = f"  {name} — {proc['cpu_percent']:.1f}% · {_fmt_mem_compact(proc['rss'])}"
            else:
                item.title = "  --"

    def _on_tick(self, _sender: Any) -> None:
        self._refresh_from_snapshot()

    def _open_dashboard(self, _sender: Any) -> None:
        webbrowser.open(f"http://{BIND_HOST}:{BIND_PORT}")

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


def main() -> int:
    """Entry point for mac-stats."""
    guard = SingleInstanceGuard()
    if not guard.acquire():
        print("mac-stats is already running.", file=sys.stderr)
        return 1

    collector = TelemetryCollector()
    collector.start()
    collector.wait_ready(timeout=2.5)

    if "--once" in sys.argv:
        try:
            print(json.dumps(collector.get_snapshot(), indent=2))
        finally:
            collector.stop()
            guard.release()
        return 0

    server = LocalStatsServer((BIND_HOST, BIND_PORT), StatsRequestHandler, collector)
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
