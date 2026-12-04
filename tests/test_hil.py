"""Unit tests for CircuitPkg HIL packet decoder and testplan evaluator."""

from __future__ import annotations

import unittest

from circuitpkg.hil.replay import evaluate_hil_against_testplan
from circuitpkg.hil.ut61eplus import decode_ut61e_packet


class TestHilLayer(unittest.TestCase):
    def test_decode_real_ut61e_dcv_packet(self) -> None:
        raw = bytes.fromhex("00 13 ab cd 10 02 31 20 33 2e 33 30 35 20 00 00 30 30 31 03 89") + bytes(44)
        reading = decode_ut61e_packet(raw)
        self.assertIsNotNone(reading)
        self.assertEqual(reading.mode, "DCV")
        self.assertEqual(reading.unit, "V")
        self.assertEqual(reading.range_label, "22V")
        self.assertAlmostEqual(reading.value, 3.305, places=3)
        self.assertFalse(reading.overload)

    def test_decode_overload_packet(self) -> None:
        raw = bytes.fromhex("00 13 ab cd 10 08 32 20 20 4f 4c 20 20 20 00 00 00 00 00 00 00") + bytes(44)
        reading = decode_ut61e_packet(raw)
        self.assertIsNotNone(reading)
        self.assertEqual(reading.mode, "OHM")
        self.assertTrue(reading.overload)
        self.assertIsNone(reading.value)

    def test_evaluate_hil_pass_and_ripple_fail(self) -> None:
        testplan = {
            "module_id": "buck_5v",
            "dmm_checks": [{"net": "5V", "expected_v": 5.0, "tolerance_pct": 3.0}],
            "scope_checks": [{"net": "5V", "max_allowed_mv": 50.0}],
        }
        rep_pass = evaluate_hil_against_testplan(
            testplan,
            dmm_readings=[{"net": "5V", "value": 5.02}],
            scope_metrics=[{"net": "5V", "vpp_mv": 28.5}],
        )
        self.assertTrue(rep_pass.overall_pass)

        rep_fail = evaluate_hil_against_testplan(
            testplan,
            dmm_readings=[{"net": "5V", "value": 5.01}],
            scope_metrics=[{"net": "5V", "vpp_mv": 115.0}],
        )
        self.assertFalse(rep_fail.overall_pass)
        self.assertEqual(rep_fail.checks[1]["status"], "fail")


if __name__ == "__main__":
    unittest.main()
