# mac-stats

Lightweight, local-only macOS telemetry in a single Python file (`monitor.py`).

`mac-stats` pairs a notch-safe menu bar ticker (`◈ 14% · 11.2G · 80%`) with a hardened dark-mode web dashboard bound strictly to `127.0.0.1:4598`.

## What It Monitors

- **CPU**: Total %, User/System split, per-core utilization, and 1/5/15m load averages.
- **Memory & Swap**: Honest macOS RAM (`available` free headroom, Active, Wired, Compressed) and Swap usage.
- **Battery & Power**: Charge %, AC/Battery source, 80% charge-hold detection, cycle count, max-capacity health %, and wattage (with graceful fallback on desktop Macs).
- **Processes**: Top 5 processes by CPU and RAM (`pid`, `name`, `cpu_percent`, `rss`) without reading process `cmdline`.

## Design & Hardening

- Zero external network calls and zero macOS Location Services prompts.
- Single-instance `fcntl.flock()` guard at `~/.mac-stats/app.lock`.
- `ThreadingHTTPServer` bound strictly to `127.0.0.1:4598` with strict `Host` header validation (`127.0.0.1:4598` / `localhost:4598`) and `textContent`-only DOM rendering.

## Run

```bash
.venv/bin/python monitor.py
```

Open the dashboard at `http://127.0.0.1:4598` or click **Open Dashboard (127.0.0.1:4598)** from the menu bar dropdown.

To print a single JSON telemetry snapshot to stdout without starting the UI:

```bash
.venv/bin/python monitor.py --once
```

## License

[MIT](LICENSE) — Copyright (c) 2026 Monowar Husain
