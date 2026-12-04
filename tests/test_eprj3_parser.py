"""Unit tests for CircuitPkg `.eprj3` parser and atomic snapshot/rollback."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.eprj3.snapshot import create_snapshot, restore_snapshot


def _build_synthetic_eprj3(root: Path) -> Path:
    proj = root / "mini_buck"
    (proj / "sch" / "Schematic1").mkdir(parents=True)
    (proj / "pcb").mkdir(parents=True)

    eprj3 = proj / "mini_buck.eprj3"
    eprj3.write_text(json.dumps({"name": "mini_buck", "content": "Test Sync Buck"}), encoding="utf-8")

    esch_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"p1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"c_u1"}||{"x":400,"y":500,"rotation":0,"attrs":{"DeviceName":"TPS5430"}}|',
        '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":4,"id":"a2"}||{"parentId":"c_u1","key":"Unique ID","value":"gge1"}|',
        '{"type":"ATTR","ticket":5,"id":"a3"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"TPS5430DDAR"}|',
        '{"type":"ATTR","ticket":6,"id":"a4"}||{"parentId":"c_u1","key":"Supplier Part","value":"C9864"}|',
        '{"type":"ATTR","ticket":7,"id":"a5"}||{"parentId":"c_u1","key":"JLCPCB Part Class","value":"Extended Part"}|',
        '{"type":"ATTR","ticket":8,"id":"a6"}||{"parentId":"c_u1","key":"Output Current","value":"3A"}|',
        '{"type":"COMPONENT","ticket":9,"id":"c_r1"}||{"x":520,"y":500,"rotation":0,"attrs":{"DeviceName":"R_0603"}}|',
        '{"type":"ATTR","ticket":10,"id":"a7"}||{"parentId":"c_r1","key":"Designator","value":"R1"}|',
        '{"type":"ATTR","ticket":11,"id":"a8"}||{"parentId":"c_r1","key":"Unique ID","value":"gge2"}|',
        '{"type":"ATTR","ticket":12,"id":"a9"}||{"parentId":"c_r1","key":"Value","value":"10k"}|',
        '{"type":"ATTR","ticket":13,"id":"a10"}||{"parentId":"c_r1","key":"Supplier Part","value":"C25804"}|',
        '{"type":"ATTR","ticket":14,"id":"a11"}||{"parentId":"c_r1","key":"JLCPCB Part Class","value":"Basic Part"}|',
        '{"type":"ATTR","ticket":15,"id":"deleted"}|||',
    ]
    (proj / "sch" / "Schematic1" / "p1.esch2").write_text("\n".join(esch_lines) + "\n", encoding="utf-8")

    epcb_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pcb1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"p_u1"}||{"x":1000,"y":1200,"angle":0,"layerId":1,"attrs":{"Unique ID":"gge1"}}|',
        '{"type":"ATTR","ticket":3,"id":"pa1"}||{"parentId":"p_u1","key":"Designator","value":"U1"}|',
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"1\\",\\"e1\\"]"}||{"padNet":"VIN_12V"}|',
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"2\\",\\"e2\\"]"}||{"padNet":"GND"}|',
        '{"type":"PAD_NET","ticket":6,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"3\\",\\"e3\\"]"}||{"padNet":"VOUT_5V"}|',
        '{"type":"COMPONENT","ticket":7,"id":"p_r1"}||{"x":1150,"y":1200,"angle":90,"layerId":1,"attrs":{"Unique ID":"gge2"}}|',
        '{"type":"ATTR","ticket":8,"id":"pa2"}||{"parentId":"p_r1","key":"Designator","value":"R1"}|',
        '{"type":"PAD_NET","ticket":9,"id":"[\\"PAD_NET\\",\\"p_r1\\",\\"1\\",\\"e4\\"]"}||{"padNet":"VOUT_5V"}|',
        '{"type":"PAD_NET","ticket":10,"id":"[\\"PAD_NET\\",\\"p_r1\\",\\"2\\",\\"e5\\"]"}||{"padNet":"FB"}|',
    ]
    (proj / "pcb" / "pcb1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")
    return eprj3


class TestEprj3ParserAndSnapshot(unittest.TestCase):
    def test_parse_synthetic_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            eprj3 = _build_synthetic_eprj3(Path(tmp))
            ir = parse_eprj3(eprj3)

            self.assertEqual(ir.project_name, "mini_buck")
            self.assertEqual(len(ir.components), 2)
            self.assertEqual(ir.components["U1"].lcsc_part, "C9864")
            self.assertEqual(ir.components["U1"].specs.get("Output Current"), "3A")
            self.assertIsNotNone(ir.components["U1"].pcb)
            self.assertEqual(ir.components["U1"].pcb.x, 1000.0)
            self.assertEqual(ir.components["R1"].nets["2"], "FB")

            rail_map = {r.net_name: r for r in ir.power_rails}
            self.assertIn("GND", rail_map)
            self.assertEqual(rail_map["GND"].kind, "ground")
            self.assertIn("VIN_12V", rail_map)
            self.assertEqual(rail_map["VIN_12V"].nominal_voltage, 12.0)
            self.assertIn("VOUT_5V", rail_map)
            self.assertEqual(rail_map["VOUT_5V"].nominal_voltage, 5.0)

            # Quoted Windows Explorer "Copy as path" string must also resolve cleanly
            ir_quoted = parse_eprj3(f'"{eprj3}"')
            self.assertEqual(ir_quoted.project_name, "mini_buck")

    def test_snapshot_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            eprj3 = _build_synthetic_eprj3(tmp_path)
            snap = create_snapshot(eprj3, snapshot_root=tmp_path / "snaps")

            # Mutate original file and add a stray file
            sch_file = eprj3.parent / "sch" / "Schematic1" / "p1.esch2"
            original_content = sch_file.read_text(encoding="utf-8")
            sch_file.write_text("CORRUPTED", encoding="utf-8")
            stray = eprj3.parent / "stray_tmp.txt"
            stray.write_text("junk", encoding="utf-8")

            restore_snapshot(snap, eprj3)
            self.assertEqual(sch_file.read_text(encoding="utf-8"), original_content)
            self.assertFalse(stray.exists())


if __name__ == "__main__":
    unittest.main()
