"""Unit tests for zero-collision designator remapping, net namespacing, and PCB anchor transform."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.extractor.packager import build_hwpm_package
from circuitpkg.transplanter.conflict import build_transplant_plan
from tests.test_extractor import _build_buck_eprj3


class TestTransplantPlanner(unittest.TestCase):
    def test_zero_collision_and_net_remapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Source Buck project has U1, R1, R2, L1, C1 and internal nets BUCK_FB, BUCK_SW
            src_eprj3 = _build_buck_eprj3(tmp_path / "src")
            src_ir = parse_eprj3(src_eprj3)
            pkg_dir = tmp_path / "pkg_buck"
            build_hwpm_package(src_ir, "buck", pkg_dir)

            # Target project ALREADY has U1, R1, R2, L1, C1 -> every designator MUST be remapped cleanly!
            tgt_eprj3 = _build_buck_eprj3(tmp_path / "tgt")
            tgt_ir = parse_eprj3(tgt_eprj3)

            plan = build_transplant_plan(
                package_dir=pkg_dir,
                target_ir=tgt_ir,
                param_overrides={"vin": "24V", "vout": "3.3V", "iout": "2A"},
                port_overrides={"5V": "AUX_3V3", "VIN_12V": "BUS_24V"},
                series="E96",
            )

            # Zero collision with existing target designators
            existing = set(tgt_ir.components.keys())
            new_des_set = set(plan.designator_map.values())
            self.assertEqual(len(new_des_set), 5)
            self.assertTrue(existing.isdisjoint(new_des_set))
            self.assertEqual(plan.designator_map["U1"], "U2")

            # External ports remapped as requested; internal nets namespaced
            self.assertEqual(plan.net_map["5V"], "AUX_3V3")
            self.assertEqual(plan.net_map["VIN_12V"], "BUS_24V")
            self.assertTrue(plan.net_map["BUCK_SW"].startswith("CPKG1_"))
            self.assertTrue(plan.net_map["BUCK_FB"].startswith("CPKG1_"))

            # PCB target coordinates preserve relative geometry (L1 was +200mil in X from U1)
            by_orig = {c.orig_designator: c for c in plan.components}
            self.assertAlmostEqual(
                by_orig["L1"].pcb_target_x_mil - by_orig["U1"].pcb_target_x_mil,
                200.0,
                places=2,
            )
            # Recalculated divider resistors flagged
            self.assertTrue(by_orig["R1"].recalculated)
            self.assertTrue(by_orig["R2"].recalculated)


if __name__ == "__main__":
    unittest.main()
