# Contributing to `mac-stats`

Contributions are welcome! `mac-stats` is developed by [iMono](https://imono.pro.bd) with a strict focus on low memory usage, zero external network calls, and single-file simplicity.

## Engineering Guardrails

- **Memory Budget (`< 60 MB phys_footprint`):** Keep idle footprint in the ~39–55 MB range and avoid heavy dependencies, embedded browsers (`WKWebView`), or unbounded in-memory caches.
- **Zero New Runtime Dependencies:** Keep runtime dependencies limited to `rumps` and `psutil` alongside the Python standard library.
- **Privacy & Security Rules:** Never inspect process `cmdline`, never look up Wi-Fi SSIDs / WAN IPs / Bluetooth MACs, never weaken `127.0.0.1` binding or `Host` header validation, and never render dynamic dashboard strings with `innerHTML`.

## Local Development Setup

```bash
git clone https://github.com/MonowarHusain/mac-stats.git
cd mac-stats
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Run Syntax Check & Unit Tests

```bash
.venv/bin/python -m py_compile monitor.py
.venv/bin/python -m unittest discover -s tests -v
```

### Run From Source / Audit Footprint

```bash
.venv/bin/python monitor.py
# Or test packaging:
./build_dmg.sh
```

## Pull Request Checklist

1. Ensure `.venv/bin/python -m unittest discover -s tests -v` passes with zero failures.
2. Add or update unit tests in `tests/` for parsing, battery decoding, or security changes.
3. Verify memory footprint on Apple Silicon stays under `60 MB phys_footprint`.
