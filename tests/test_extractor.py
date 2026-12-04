"""Unit tests for subcircuit extraction, formula dissection, .hwpm packaging, and E24/E96 recalculation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.extractor.packager import build_hwpm_package
from circuitpkg.extractor.subcircuit import list_modules
from circuitpkg.transplanter.calc import SafetyBoundError, plan_parametric_recalc, solve_feedback_divider


def _build_buck_eprj3(root: Path) -> Path:
    """Create a realistic synthetic TPS5430 12V->5V Buck `.eprj3` project with embedded SYMBOL pin names."""
    proj = root / "buck_source"
    (proj / "sch" / "Schematic1").mkdir(parents=True)
    (proj / "pcb").mkdir(parents=True)

    eprj3 = proj / "buck_source.eprj3"
    eprj3.write_text(json.dumps({"name": "buck_source", "content": "TPS5430 12V to 5V Buck"}), encoding="utf-8")

    esch_lines = [
        # Embedded SYMBOL for TPS5430 so parser extracts real Pin Number -> Pin Name
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_tps5430"}|',
        '{"type":"ATTR","ticket":2,"id":"s1"}||{"parentId":"pin1","key":"Pin Number","value":"7"}|',
        '{"type":"ATTR","ticket":3,"id":"s2"}||{"parentId":"pin1","key":"Pin Name","value":"VIN"}|',
        '{"type":"ATTR","ticket":4,"id":"s3"}||{"parentId":"pin2","key":"Pin Number","value":"4"}|',
        '{"type":"ATTR","ticket":5,"id":"s4"}||{"parentId":"pin2","key":"Pin Name","value":"VSENSE"}|',
        '{"type":"ATTR","ticket":6,"id":"s5"}||{"parentId":"pin3","key":"Pin Number","value":"8"}|',
        '{"type":"ATTR","ticket":7,"id":"s6"}||{"parentId":"pin3","key":"Pin Name","value":"PH"}|',
        '{"type":"ATTR","ticket":8,"id":"s7"}||{"parentId":"pin4","key":"Pin Number","value":"6"}|',
        '{"type":"ATTR","ticket":9,"id":"s8"}||{"parentId":"pin4","key":"Pin Name","value":"GND"}|',
        # SCH_PAGE
        '{"type":"DOCHEAD","ticket":10}||{"docType":"SCH_PAGE","uuid":"page1"}|',
        '{"type":"COMPONENT","ticket":11,"id":"c_u1"}||{"x":400,"y":500,"rotation":0,"attrs":{"DeviceName":"TPS5430DDAR"}}|',
        '{"type":"ATTR","ticket":12,"id":"a1"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":13,"id":"a2"}||{"parentId":"c_u1","key":"Symbol","value":"sym_tps5430"}|',
        '{"type":"ATTR","ticket":14,"id":"a3"}||{"parentId":"c_u1","key":"Unique ID","value":"gge1"}|',
        '{"type":"ATTR","ticket":15,"id":"a4"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"TPS5430DDAR"}|',
        '{"type":"ATTR","ticket":16,"id":"a5"}||{"parentId":"c_u1","key":"Supplier Part","value":"C9864"}|',
        '{"type":"ATTR","ticket":17,"id":"a6"}||{"parentId":"c_u1","key":"Voltage - Supply","value":"36V"}|',
        '{"type":"ATTR","ticket":18,"id":"a7"}||{"parentId":"c_u1","key":"Output Current","value":"3A"}|',
        '{"type":"ATTR","ticket":19,"id":"a8"}||{"parentId":"c_u1","key":"JLCPCB Part Class","value":"Extended Part"}|',
        # R_top = 10k (5V -> FB), R_bot = 3.24k (FB -> GND) => Vout = 1.221 * (1 + 10/3.24) = 4.989V
        '{"type":"COMPONENT","ticket":20,"id":"c_r1"}||{"x":550,"y":520,"rotation":0,"attrs":{}}|',
        '{"type":"ATTR","ticket":21,"id":"a9"}||{"parentId":"c_r1","key":"Designator","value":"R1"}|',
        '{"type":"ATTR","ticket":22,"id":"a10"}||{"parentId":"c_r1","key":"Unique ID","value":"gge2"}|',
        '{"type":"ATTR","ticket":23,"id":"a11"}||{"parentId":"c_r1","key":"Resistance","value":"10kΩ"}|',
        '{"type":"ATTR","ticket":24,"id":"a12"}||{"parentId":"c_r1","key":"Supplier Part","value":"C25804"}|',
        '{"type":"ATTR","ticket":25,"id":"a13"}||{"parentId":"c_r1","key":"JLCPCB Part Class","value":"Basic Part"}|',
        '{"type":"COMPONENT","ticket":26,"id":"c_r2"}||{"x":550,"y":460,"rotation":0,"attrs":{}}|',
        '{"type":"ATTR","ticket":27,"id":"a14"}||{"parentId":"c_r2","key":"Designator","value":"R2"}|',
        '{"type":"ATTR","ticket":28,"id":"a15"}||{"parentId":"c_r2","key":"Unique ID","value":"gge3"}|',
        '{"type":"ATTR","ticket":29,"id":"a16"}||{"parentId":"c_r2","key":"Resistance","value":"3.24kΩ"}|',
        '{"type":"ATTR","ticket":30,"id":"a17"}||{"parentId":"c_r2","key":"Supplier Part","value":"C25890"}|',
        '{"type":"ATTR","ticket":31,"id":"a18"}||{"parentId":"c_r2","key":"JLCPCB Part Class","value":"Basic Part"}|',
        # Output Inductor L1 & Cap C1
        '{"type":"COMPONENT","ticket":32,"id":"c_l1"}||{"x":480,"y":520,"rotation":0,"attrs":{}}|',
        '{"type":"ATTR","ticket":33,"id":"a19"}||{"parentId":"c_l1","key":"Designator","value":"L1"}|',
        '{"type":"ATTR","ticket":34,"id":"a20"}||{"parentId":"c_l1","key":"Unique ID","value":"gge4"}|',
        '{"type":"ATTR","ticket":35,"id":"a21"}||{"parentId":"c_l1","key":"Inductance","value":"22uH"}|',
        '{"type":"COMPONENT","ticket":36,"id":"c_c1"}||{"x":520,"y":460,"rotation":0,"attrs":{}}|',
        '{"type":"ATTR","ticket":37,"id":"a22"}||{"parentId":"c_c1","key":"Designator","value":"C1"}|',
        '{"type":"ATTR","ticket":38,"id":"a23"}||{"parentId":"c_c1","key":"Unique ID","value":"gge5"}|',
        '{"type":"ATTR","ticket":39,"id":"a24"}||{"parentId":"c_c1","key":"Capacitance","value":"22uF"}|',
        '{"type":"ATTR","ticket":40,"id":"a25"}||{"parentId":"c_c1","key":"Voltage Rated","value":"16V"}|',
    ]
    (proj / "sch" / "Schematic1" / "p1.esch2").write_text("\n".join(esch_lines) + "\n", encoding="utf-8")

    epcb_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pcb1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"p_u1"}||{"x":1000,"y":1000,"angle":0,"layerId":1,"attrs":{"Unique ID":"gge1"}}|',
        '{"type":"ATTR","ticket":3,"id":"pa1"}||{"parentId":"p_u1","key":"Designator","value":"U1"}|',
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"7\\",\\"e1\\"]"}||{"padNet":"VIN_12V"}|',
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"4\\",\\"e2\\"]"}||{"padNet":"BUCK_FB"}|',
        '{"type":"PAD_NET","ticket":6,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"8\\",\\"e3\\"]"}||{"padNet":"BUCK_SW"}|',
        '{"type":"PAD_NET","ticket":7,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"6\\",\\"e4\\"]"}||{"padNet":"GND"}|',
        '{"type":"COMPONENT","ticket":8,"id":"p_r1"}||{"x":1150,"y":1050,"angle":0,"layerId":1,"attrs":{"Unique ID":"gge2"}}|',
        '{"type":"ATTR","ticket":9,"id":"pa2"}||{"parentId":"p_r1","key":"Designator","value":"R1"}|',
        '{"type":"PAD_NET","ticket":10,"id":"[\\"PAD_NET\\",\\"p_r1\\",\\"1\\",\\"e5\\"]"}||{"padNet":"5V"}|',
        '{"type":"PAD_NET","ticket":11,"id":"[\\"PAD_NET\\",\\"p_r1\\",\\"2\\",\\"e6\\"]"}||{"padNet":"BUCK_FB"}|',
        '{"type":"COMPONENT","ticket":12,"id":"p_r2"}||{"x":1150,"y":950,"angle":0,"layerId":1,"attrs":{"Unique ID":"gge3"}}|',
        '{"type":"ATTR","ticket":13,"id":"pa3"}||{"parentId":"p_r2","key":"Designator","value":"R2"}|',
        '{"type":"PAD_NET","ticket":14,"id":"[\\"PAD_NET\\",\\"p_r2\\",\\"1\\",\\"e7\\"]"}||{"padNet":"BUCK_FB"}|',
        '{"type":"PAD_NET","ticket":15,"id":"[\\"PAD_NET\\",\\"p_r2\\",\\"2\\",\\"e8\\"]"}||{"padNet":"GND"}|',
        '{"type":"COMPONENT","ticket":16,"id":"p_l1"}||{"x":1200,"y":1000,"angle":0,"layerId":1,"attrs":{"Unique ID":"gge4"}}|',
        '{"type":"ATTR","ticket":17,"id":"pa4"}||{"parentId":"p_l1","key":"Designator","value":"L1"}|',
        '{"type":"PAD_NET","ticket":18,"id":"[\\"PAD_NET\\",\\"p_l1\\",\\"1\\",\\"e9\\"]"}||{"padNet":"BUCK_SW"}|',
        '{"type":"PAD_NET","ticket":19,"id":"[\\"PAD_NET\\",\\"p_l1\\",\\"2\\",\\"e10\\"]"}||{"padNet":"5V"}|',
        '{"type":"COMPONENT","ticket":20,"id":"p_c1"}||{"x":1300,"y":1000,"angle":90,"layerId":1,"attrs":{"Unique ID":"gge5"}}|',
        '{"type":"ATTR","ticket":21,"id":"pa5"}||{"parentId":"p_c1","key":"Designator","value":"C1"}|',
        '{"type":"PAD_NET","ticket":22,"id":"[\\"PAD_NET\\",\\"p_c1\\",\\"1\\",\\"e11\\"]"}||{"padNet":"5V"}|',
        '{"type":"PAD_NET","ticket":23,"id":"[\\"PAD_NET\\",\\"p_c1\\",\\"2\\",\\"e12\\"]"}||{"padNet":"GND"}|',
    ]
    (proj / "pcb" / "pcb1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")
    return eprj3


class TestExtractorAndParametricCalc(unittest.TestCase):
    def test_extract_buck_and_recalc_to_3v3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            eprj3 = _build_buck_eprj3(tmp_path)
            ir = parse_eprj3(eprj3)

            cands = list_modules(ir)
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0].module_type, "buck_converter")

            pkg_dir = tmp_path / "pkg_buck"
            res = build_hwpm_package(ir, "buck", pkg_dir)
            self.assertEqual(res["core_designator"], "U1")
            self.assertEqual(res["component_count"], 5)
            self.assertTrue((pkg_dir / "formula_card.md").exists())
            self.assertTrue((pkg_dir / "hil_testplan.json").exists())

            manifest = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["tunable_parameters"][0]["vref_v"], 1.221)
            self.assertAlmostEqual(manifest["tunable_parameters"][0]["current_vout_v"], 4.989, places=2)

            # Parametric recalculation: 12V->5V adapted to 24V->3.3V @ 2A
            plan = plan_parametric_recalc(manifest, {"vin": "24V", "vout": "3.3V", "iout": "2A"}, series="E96")
            self.assertIsNotNone(plan.divider)
            self.assertLess(plan.divider.error_pct, 1.0)
            self.assertEqual(plan.recommended_vin_cap_v, 50.0)
            self.assertEqual(plan.recommended_vout_cap_v, 10.0)
            self.assertEqual(len(plan.changes), 2)

            # Safety guardrail: Vin=48V > 36V max must raise SafetyBoundError
            with self.assertRaises(SafetyBoundError):
                plan_parametric_recalc(manifest, {"vin": "48V", "vout": "5V"})

    def test_e24_and_e96_accuracy(self) -> None:
        sol_e96 = solve_feedback_divider(vout_target_v=3.3, vref_v=0.8, series="E96")
        self.assertLess(sol_e96.error_pct, 0.5)
        sol_e24 = solve_feedback_divider(vout_target_v=5.0, vref_v=0.6, series="E24")
        self.assertLess(sol_e24.error_pct, 1.5)


if __name__ == "__main__":
    unittest.main()
