# Changelog

All notable changes to `mac-stats` (`developed by iMono`) are documented in this file.

## v1.1.0 (2026-12-04)

Studio release focusing on Activity Monitor-calibrated telemetry accuracy, standalone Finder `.app` resilience, automated verification, and Apple Silicon CI/CD.

### Highlights

- **Single-Instance `fcntl.flock` & Rotating Log:** Acquires a non-blocking exclusive lock on `~/.mac-stats/mac-stats.lock`; duplicate launches open the live local dashboard (`http://127.0.0.1:4598`) and exit `0`. Added a `RotatingFileHandler` at `~/.mac-stats/mac-stats.log` (`1 MB`, `2` backups) plus an **Open Logs Folder** menu item.
- **Calibrated RAM & Network Accuracy:** Added `parse_vm_stat()` to compute Activity Monitor-accurate `App`, `Wired`, `Compressed`, `Used = App + Wired + Compressed`, and `Free` in binary GiB (`1024**3`) with graceful `psutil` fallback. Scoped `collect_network_raw()` strictly to the active physical interface (`en0`) rather than summing virtual bridges, loopback, or VPN tunnels.
- **Automated Unit Test Suite (`tests/test_telemetry.py`):** Added stdlib `unittest` coverage for 64-bit signed battery amperage decoding, `vm_stat` RAM parsing, Unicode `sparkline()` edge cases, and `Host` header `403` enforcement.
- **Branded Native `.app` & Verified DMG Packaging:** Bundled custom `MacStats.icns` squircle app icon, adaptive Light/Dark menu bar template icon (`template=True`), Finder `PATH` guard, branded `600×360` DMG background (`assets/dmg-background.png`), symlink-safe `ditto` staging, `hdiutil verify`, and `MacStats-arm64.dmg.sha256` checksum.
- **Apple Silicon CI/CD & Repo Hygiene:** Added `macos-15` GitHub Actions CI & automated tag-release workflows alongside `SECURITY.md`, `CONTRIBUTING.md`, and issue templates.

## v1.0.0 (2026-12-02)

Initial stable release of **mac-stats** — single-file, zero-outbound-network macOS system telemetry (`monitor.py`) with a notch-safe menu bar pill and hardened localhost dashboard.

### Highlights

- **Ultra-Low Resource Overhead:** Measured `~49 MB` `phys_footprint` and `~0.0%` idle CPU via split-cadence background collectors, `heapq.nlargest` top-process selection, `NSRunLoopCommonModes` timer refresh (live updates while dropdown is open), and `objc.autorelease_pool()` drainage.
- **Notch-Safe Menu Bar Pill & Live Battery Flow:** Compact configurable menu bar pill (`CPU`, `RAM`, `Battery`, `GPU`) with live signed battery power flow (`+W` charging / `-W` discharging), `80%` AC hold detection, adapter wattage/voltage/amperage, cycle count, and Apple Silicon `plistlib` (`AppleSmartBattery`) telemetry.
- **Cascading Left/Right Detail Panels:** Native `rumps.MenuItem` cascading submenus for **Battery**, **RAM**, **Network**, and **GPU** updated in-place without spawning heavy `WKWebView` windows.
- **9 Live Telemetry Collectors:** CPU & per-core breakdown, Apple Silicon `IOAccelerator` GPU, honest Unified Memory & Swap (`vm_stat` compressed/active/wired/free), Disk capacity & APFS I/O with sleep/wake spike guard, Physical `en*` Network & `utun*` VPN detection, Thermal pressure & `pmset` sleep assertions, Bluetooth device battery levels, multi-timezone World Clocks, and active localhost `LISTEN` ports.
- **365-Day SQLite WAL History:** Automatic persistent peak rollups in `~/.mac-stats/history.db` surfaced in interactive dashboard history charts (`7d` / `30d` / `365d`).
- **Hardened Local Dashboard & JSON API:** `ThreadingHTTPServer` bound strictly to `127.0.0.1:4598` with `Host` header validation (`403` on mismatch), strict `CSP`, `X-Frame-Options: DENY`, `X-Powered-By: iMono/mac-stats`, `.textContent`-only DOM rendering (zero raw `innerHTML`), `GET /api/stats` (including `meta`), and `POST /api/refresh`.
- **LaunchAgent CLI & Privacy Guarantees:** `--install-agent`, `--uninstall-agent`, `--once`, `--port`, and `-v`/`--version` flags; zero outbound sockets, zero Location Services prompts, and process `name`-only inspection (never `cmdline`).
- **iMono Branding:** Added `iMono` (`https://imono.pro.bd`) metadata constants, `--version` output, `About mac-stats · iMono` menu dialog, dashboard lockup/footer, and monochrome inline SVG favicon.
