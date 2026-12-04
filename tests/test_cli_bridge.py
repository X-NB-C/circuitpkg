"""Unit tests for EasyEDA Pro CLI bridge envelope parsing."""

from __future__ import annotations

import unittest

from circuitpkg.cli_bridge.client import _extract_json_envelope


class TestCliBridge(unittest.TestCase):
    def test_extract_clean_json(self) -> None:
        data = _extract_json_envelope('{"ok":true,"value":{"connected":true},"durationMs":5}')
        self.assertIsNotNone(data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["value"]["connected"])

    def test_extract_json_after_noise_lines(self) -> None:
        raw = 'some debug log\n{"ok":false,"error":{"code":"TIMEOUT"}}'
        data = _extract_json_envelope(raw)
        self.assertIsNotNone(data)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["code"], "TIMEOUT")


if __name__ == "__main__":
    unittest.main()
