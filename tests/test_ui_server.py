"""Unit tests for the local CircuitPkg Web workbench API facade."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from circuitpkg.ui.server import CircuitPkgApi
from tests.test_extractor import _build_buck_eprj3


class TestUiServerApi(unittest.TestCase):
    def test_extract_register_and_compose_through_ui_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            ws.mkdir()
            buck_eprj3 = _build_buck_eprj3(tmp_path / "src")

            api = CircuitPkgApi(workspace_root=ws)
            listed = api.list_project_modules(str(buck_eprj3))
            self.assertTrue(listed["ok"])
            self.assertEqual(len(listed["modules"]), 1)

            ext = api.extract_and_register(str(buck_eprj3), "U1")
            self.assertTrue(ext["ok"])
            self.assertIn("公式拆解卡", ext["formula_card_md"])

            reg = api.get_registry()
            self.assertEqual(reg["total"], 1)

            comp = api.compose("我要做一个24V输入，输出3.3V 2A降压电源板", online_oshwhub=False)
            self.assertTrue(comp["ok"])
            self.assertEqual(comp["fusion_plan"]["steps"][0]["status"], "matched")


if __name__ == "__main__":
    unittest.main()
