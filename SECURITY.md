# Security Policy

## Security & Privacy Architecture

`mac-stats` (`developed by iMono`) is engineered to be safe for continuous background execution on macOS:

- **Loopback-Only HTTP Binding:** The embedded `ThreadingHTTPServer` binds strictly to `127.0.0.1` (`4598..4610`), never `0.0.0.0`.
- **DNS-Rebinding Defense (`Host` Header Validation):** Every HTTP request must supply `Host: 127.0.0.1:<port>` or `localhost:<port>`. Mismatched `Host` headers receive `403 Forbidden`.
- **No Cross-Origin Relaxation & Hardened Headers:** Omits `Access-Control-Allow-Origin` and sends `Content-Security-Policy: default-src 'self' 'unsafe-inline'; img-src 'self' data:`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **XSS-Safe Web UI:** All dynamic telemetry fields in the dashboard use `.textContent` / SVG DOM nodes — zero raw `innerHTML`.
- **Zero Outbound Network Sockets:** `mac-stats` makes zero external API requests or telemetry callbacks.
- **Process & Sensor Privacy:** Reads process `name` only (never `cmdline` arguments), omits WAN IPs, Wi-Fi SSIDs (no Location Services prompts), and Bluetooth MAC addresses.

## Reporting a Vulnerability

If you discover a security or privacy issue in `mac-stats`, please **do not** open a public issue with exploit details.

1. Report privately via GitHub Security Advisories (`Security` tab -> `Report a vulnerability`) at `https://github.com/MonowarHusain/mac-stats/security/advisories/new`, or reach out via `https://imono.pro.bd`.
2. Include macOS version, steps to reproduce, and affected component (`monitor.py`, HTTP server, or packaging scripts).

We will acknowledge reports within 48 hours and release a patched build promptly.
