"""Unit tests for mac-stats telemetry parsing, formatting, and security."""

from __future__ import annotations

import http.client
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import monitor  # noqa: E402


SAMPLE_VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                    10000.
Pages active:                                 200000.
Pages inactive:                               200000.
Pages speculative:                              2000.
Pages wired down:                             150000.
Pages purgeable:                                5000.
Anonymous pages:                              260000.
Pages occupied by compressor:                 300000.
"""


class TestBatteryDecoding(unittest.TestCase):
    """Verify signed 64-bit AppleSmartBattery amperage and wattage decoding."""

    def test_to_signed_64_positive_wrapped_negative_and_zero(self) -> None:
        self.assertEqual(monitor._to_signed_64(1500), 1500)
        self.assertEqual(monitor._to_signed_64((1 << 64) - 1250), -1250)
        self.assertEqual(monitor._to_signed_64(0), 0)
        self.assertIsNone(monitor._to_signed_64(None))

    def test_collect_battery_charging_discharging_and_hold(self) -> None:
        charging_ioreg = {
            "BatteryInstalled": True,
            "ExternalConnected": True,
            "IsCharging": True,
            "CurrentCapacity": 64,
            "MaxCapacity": 100,
            "Voltage": 12000,
            "InstantAmperage": 2000,
        }
        with mock.patch.object(monitor, "_read_ioreg_battery", return_value=charging_ioreg), mock.patch.object(
            monitor.psutil, "sensors_battery", return_value=None
        ):
            res = monitor.collect_battery()
        self.assertEqual(res["current_ma"], 2000)
        self.assertEqual(res["power_w"], 24.0)
        self.assertEqual(res["state"], "charging")

        discharging_ioreg = {
            "BatteryInstalled": True,
            "ExternalConnected": False,
            "IsCharging": False,
            "CurrentCapacity": 72,
            "MaxCapacity": 100,
            "Voltage": 12000,
            "InstantAmperage": (1 << 64) - 1500,
        }
        with mock.patch.object(monitor, "_read_ioreg_battery", return_value=discharging_ioreg), mock.patch.object(
            monitor.psutil, "sensors_battery", return_value=None
        ):
            res = monitor.collect_battery()
        self.assertEqual(res["current_ma"], -1500)
        self.assertEqual(res["power_w"], -18.0)
        self.assertEqual(res["state"], "discharging")

        hold_ioreg = {
            "BatteryInstalled": True,
            "ExternalConnected": True,
            "IsCharging": False,
            "CurrentCapacity": 80,
            "MaxCapacity": 100,
            "Voltage": 12000,
            "InstantAmperage": 0,
        }
        with mock.patch.object(monitor, "_read_ioreg_battery", return_value=hold_ioreg), mock.patch.object(
            monitor.psutil, "sensors_battery", return_value=None
        ):
            res = monitor.collect_battery()
        self.assertEqual(res["current_ma"], 0)
        self.assertEqual(res["power_w"], 0.0)
        self.assertEqual(res["state"], "hold_ac")


class TestVmStatParser(unittest.TestCase):
    """Verify vm_stat Activity Monitor RAM breakdown math."""

    def test_parse_vm_stat_math(self) -> None:
        total_bytes = 16 * (1024 ** 3)
        parsed = monitor.parse_vm_stat(SAMPLE_VM_STAT, total_bytes=total_bytes)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        psize = 16384
        expected_app = (260000 - 5000) * psize
        expected_wired = 150000 * psize
        expected_comp = 300000 * psize
        expected_used = expected_app + expected_wired + expected_comp
        self.assertEqual(parsed["page_size"], psize)
        self.assertEqual(parsed["app_bytes"], expected_app)
        self.assertEqual(parsed["wired_bytes"], expected_wired)
        self.assertEqual(parsed["compressed_bytes"], expected_comp)
        self.assertEqual(parsed["used_bytes"], expected_used)
        self.assertEqual(parsed["free_bytes"], total_bytes - expected_used)
        self.assertEqual(parsed["raw_free_bytes"], (10000 + 2000) * psize)

    def test_parse_vm_stat_invalid_returns_none(self) -> None:
        self.assertIsNone(monitor.parse_vm_stat("", total_bytes=16 * (1024 ** 3)))
        self.assertIsNone(monitor.parse_vm_stat("invalid output", total_bytes=16 * (1024 ** 3)))


class TestSparkline(unittest.TestCase):
    """Verify compact Unicode sparkline edge cases."""

    def test_empty(self) -> None:
        self.assertEqual(monitor.sparkline([]), "▁▁▁▁▁▁▁▁")

    def test_flat(self) -> None:
        self.assertEqual(monitor.sparkline([0.0, 0.0, 0.0], min_val=0.0), "▁▁▁")
        self.assertEqual(monitor.sparkline([42.0, 42.0, 42.0], min_val=42.0), "▁▁▁")

    def test_spike(self) -> None:
        out = monitor.sparkline([0.0, 50.0, 100.0], min_val=0.0, max_val=100.0)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0], "▁")
        self.assertEqual(out[-1], "█")


class TestHostHeaderSecurity(unittest.TestCase):
    """Verify HTTP server rejects mismatched Host headers with 403."""

    def test_host_header_enforcement(self) -> None:
        fake_collector = types.SimpleNamespace(
            get_snapshot=lambda: {"app": "mac-stats", "version": monitor.APP_VERSION},
            update_config=lambda cfg: cfg,
            trigger_refresh=lambda: None,
        )
        server = monitor.LocalStatsServer(("127.0.0.1", 0), monitor.StatsRequestHandler, fake_collector)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn_evil = http.client.HTTPConnection("127.0.0.1", server.port, timeout=2)
            conn_evil.putrequest("GET", "/api/stats", skip_host=True)
            conn_evil.putheader("Host", "evil.com")
            conn_evil.endheaders()
            evil_resp = conn_evil.getresponse()
            evil_resp.read()
            conn_evil.close()
            self.assertEqual(evil_resp.status, 403)

            conn_ok = http.client.HTTPConnection("127.0.0.1", server.port, timeout=2)
            conn_ok.request("GET", "/api/stats", headers={"Host": f"127.0.0.1:{server.port}"})
            ok_resp = conn_ok.getresponse()
            ok_resp.read()
            conn_ok.close()
            self.assertEqual(ok_resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
