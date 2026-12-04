# mac-stats

[![CI](https://github.com/MonowarHusain/mac-stats/actions/workflows/ci.yml/badge.svg)](https://github.com/MonowarHusain/mac-stats/actions/workflows/ci.yml)

`mac-stats` · developed by [iMono](https://imono.pro.bd)

Single-file, privacy-first macOS system telemetry (`monitor.py`) pairing a notch-safe menu bar pill with a hardened localhost web dashboard (`127.0.0.1:4598`) and 365-day SQLite WAL peak history.

**Live Interactive Showcase:** https://monowarhusain.github.io/mac-stats/

---

## Telemetry Modules (9 Core Collectors)

1. **CPU & Load (`2s`)** — Total utilization, User/System split, per-core bars, and 1/5/15-minute load averages.
2. **Apple Silicon GPU (`10s`)** — `IOAccelerator` `Device Utilization %`, `Renderer Utilization %`, `Tiler Utilization %`, and allocated/in-use GPU memory (with Intel/AMD fallback or `N/A`).
3. **Unified Memory & Swap (`2s`)** — Honest macOS RAM (`psutil.virtual_memory().available` free headroom, Active, Wired, and `vm_stat` Compressed footprint) plus Swap used/total.
4. **Battery & Power / Uptime (`2s`)** — Charge %, AC/Battery power source, `80%` charge-hold detection, cycle count, max capacity health %, wattage (`psutil` + `pmset` + `ioreg`), and System Uptime fallback on battery-less desktop Macs.
5. **Disk I/O (`2s`)** — Root APFS `/` capacity (`used`/`free` GB) and live read/write `MB/s` with sleep/wake spike guard (`dt > 10s` discard).
6. **Network & VPN (`2s`)** — Physical `en*` interface live upload/download `KB/s` (`MB/s`), session RX/TX totals, local LAN IPv4, and routed `utun*` VPN tunnel status.
7. **Thermal & Sleep Assertions (`10s`)** — macOS thermal pressure (`Nominal` / `Fair` / `Serious` / `Critical`) and `pmset -g assertions` inspection for active `caffeinate` or `PreventUserIdleSystemSleep`.
8. **Bluetooth Devices (`60s`)** — Connected headphones, AirPods (`L`/`R`/`Case`), mice, and keyboards with battery % via `system_profiler` + `ioreg`.
9. **World Clock & Localhost Ports (`60s`)** — DST-accurate multi-timezone clocks (`zoneinfo.ZoneInfo`, configurable in `~/.mac-stats/config.json`) and active TCP `LISTEN` port scanner via `lsof`, backed by a 365-day `SQLite` WAL peak store (`~/.mac-stats/history.db`).

---

## Comparison: `mac-stats` vs. `exelban/stats`

| Feature | `mac-stats` (v1.1) | `exelban/stats` |
| --- | --- | --- |
| **Architecture** | Single-file Python (`monitor.py`) | Multi-module Swift app bundle |
| **Menu Bar Layout** | Notch-safe single pill (`◈ 14% · 11.2G · 80%`) with per-metric toggles | Multiple separate menu bar widgets |
| **RAM Footprint** | **`~55 MB phys_footprint`** (`56 MB` peak) on Apple Silicon | **`~185 MB phys_footprint`** (`188 MB` peak) across multi-module SwiftUI/AppKit widgets |
| **Outbound Network** | **Zero** outbound sockets (strictly offline) | Optional update/external IP checks |
| **Location Services** | **Zero** Location Services prompts (no Wi-Fi SSID queries) | Prompts for Location Services to read Wi-Fi SSID |
| **Local JSON API** | Built-in `GET /api/stats` & `POST /api/refresh` on `127.0.0.1` | No built-in HTTP JSON API |
| **Long-Term Peaks** | 365-day SQLite WAL rollup (`~/.mac-stats/history.db`) | In-memory / short-window charts |

> **Benchmark Note (`phys_footprint` vs. `RSS`):** Measured via `footprint` on Apple Silicon. macOS Activity Monitor tracks `phys_footprint` (real private + compressed memory), whereas raw `RSS` can make native apps with compressed pages look artificially smaller.

---

## Security & Privacy Model

- **Loopback-Only Binding**: `ThreadingHTTPServer` binds strictly to `127.0.0.1` (auto-stepping across `4598..4610` if occupied).
- **Host Header Enforcement**: Rejects any request whose `Host` header is not `127.0.0.1:<port>` or `localhost:<port>` with `403 Forbidden`.
- **Hardened HTTP Headers**: Omits `Access-Control-Allow-Origin` and sends `Content-Security-Policy: default-src 'self' 'unsafe-inline'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.
- **No Sensitive Metadata**: Reads only process `name` (never `cmdline`) and omits WAN IPs, Wi-Fi SSIDs, and Bluetooth hardware MAC addresses.
- **XSS-Safe Dashboard**: All dynamic values in the web UI are rendered via `.textContent` / `document.createElement` / SVG DOM nodes — zero raw `innerHTML`.
- **Single-Instance Guard**: Uses `fcntl.flock()` on `~/.mac-stats/mac-stats.lock` so duplicate launches open the active dashboard instead of spawning extra menu bar items.

---

## Quick Start

### Install via DMG (Apple Silicon)

1. Download `MacStats-arm64.dmg` (and optional `MacStats-arm64.dmg.sha256`) from [GitHub Releases](https://github.com/MonowarHusain/mac-stats/releases) and verify the checksum:

```bash
shasum -a 256 -c MacStats-arm64.dmg.sha256
```

2. Open `MacStats-arm64.dmg` (includes the native `--onedir` **MacStats.app** bundle, custom `MacStats.icns` squircle app icon, and adaptive Light/Dark Mode menu bar template icon), then drag **MacStats.app** into **Applications**.
3. Because this open-source build is ad-hoc signed rather than Apple-notarized, clear the Gatekeeper quarantine flag before first launch:

```bash
xattr -cr /Applications/MacStats.app
```

4. Open **MacStats.app** from Applications or Finder (runs strictly in the menu bar with `LSUIElement = true`, zero Dock icon, and full Finder `PATH` discovery).

### 1. Run Directly in Virtualenv

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python monitor.py
```

Open the dashboard at `http://127.0.0.1:4598` or click **Open Dashboard (127.0.0.1:4598)** in the menu bar dropdown.

### 2. Install as Login LaunchAgent (`--install-agent`)

```bash
# Auto-start at login via ~/Library/LaunchAgents/com.imono.mac-stats.plist
.venv/bin/python monitor.py --install-agent

# Remove LaunchAgent
.venv/bin/python monitor.py --uninstall-agent

# Optional: specify a preferred starting port (falls back across +12 ports if busy)
.venv/bin/python monitor.py --port 4598
```

### 3. Customize World Clocks (`~/.mac-stats/config.json`)

Menu bar pill toggles (`Show CPU`, `Show RAM`, `Show Battery`, `Show GPU`) are saved automatically from the dropdown. You can also customize IANA timezones in `~/.mac-stats/config.json`:

```json
{
  "timezones": ["Asia/Dhaka", "America/New_York", "Europe/London", "UTC"],
  "pill": { "cpu": true, "ram": true, "battery": true, "gpu": false }
}
```

---

## Local JSON API (`curl` Examples)

```bash
# Full live snapshot (CPU, GPU, RAM, Disk, Network, Battery, Bluetooth, Clocks, Ports, 365d History)
curl -s http://127.0.0.1:4598/api/stats | python3 -m json.tool

# Check CPU, honest available RAM, and thermal state
curl -s http://127.0.0.1:4598/api/stats | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['cpu']['total_percent'], round(d['memory']['available']/1e9,1), d['sensors']['thermal'])"

# Trigger immediate slow/medium sensor refresh
curl -s -X POST http://127.0.0.1:4598/api/refresh

# Print one CLI snapshot without launching the menu bar UI
.venv/bin/python monitor.py --once
```

---

## License

[MIT](LICENSE) — Copyright (c) 2026 [Monowar Husain](https://github.com/MonowarHusain) · Developed by [iMono](https://imono.pro.bd)
