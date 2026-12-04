"""Unit tests for open-source module registry, requirement decomposition, and multi-module fusion composer."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from circuitpkg.composer.planner import (
    compose_fusion_plan,
    decompose_requirements,
    execute_fusion_plan,
    render_fusion_plan_markdown,
)
from circuitpkg.registry.store import register_eprj3_project, search_registry
from tests.test_extractor import _build_buck_eprj3


def _build_ldo_eprj3(root: Path) -> Path:
    proj = root / "ldo_source"
    (proj / "sch" / "Schematic1").mkdir(parents=True)
    (proj / "pcb").mkdir(parents=True)
    eprj3 = proj / "ldo_source.eprj3"
    eprj3.write_text(json.dumps({"name": "ldo_source", "content": "ME6211 5V to 3.3V LDO"}), encoding="utf-8")

    esch_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"sym_ldo"}|',
        '{"type":"ATTR","ticket":2,"id":"s1"}||{"parentId":"p1","key":"Pin Number","value":"1"}|',
        '{"type":"ATTR","ticket":3,"id":"s2"}||{"parentId":"p1","key":"Pin Name","value":"VIN"}|',
        '{"type":"ATTR","ticket":4,"id":"s3"}||{"parentId":"p2","key":"Pin Number","value":"2"}|',
        '{"type":"ATTR","ticket":5,"id":"s4"}||{"parentId":"p2","key":"Pin Name","value":"GND"}|',
        '{"type":"ATTR","ticket":6,"id":"s5"}||{"parentId":"p3","key":"Pin Number","value":"5"}|',
        '{"type":"ATTR","ticket":7,"id":"s6"}||{"parentId":"p3","key":"Pin Name","value":"VOUT"}|',
        '{"type":"DOCHEAD","ticket":8}||{"docType":"SCH_PAGE","uuid":"page1"}|',
        '{"type":"COMPONENT","ticket":9,"id":"c_u1"}||{"x":400,"y":500,"rotation":0,"attrs":{}}|',
        '{"type":"ATTR","ticket":10,"id":"a1"}||{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":11,"id":"a2"}||{"parentId":"c_u1","key":"Symbol","value":"sym_ldo"}|',
        '{"type":"ATTR","ticket":12,"id":"a3"}||{"parentId":"c_u1","key":"Unique ID","value":"gge10"}|',
        '{"type":"ATTR","ticket":13,"id":"a4"}||{"parentId":"c_u1","key":"Manufacturer Part","value":"ME6211C33M5G-N"}|',
        '{"type":"ATTR","ticket":14,"id":"a5"}||{"parentId":"c_u1","key":"Supplier Part","value":"C82942"}|',
        '{"type":"ATTR","ticket":15,"id":"a6"}||{"parentId":"c_u1","key":"Voltage - Supply","value":"6V"}|',
        '{"type":"ATTR","ticket":16,"id":"a7"}||{"parentId":"c_u1","key":"Output Voltage","value":"3.3V"}|',
        '{"type":"ATTR","ticket":17,"id":"a8"}||{"parentId":"c_u1","key":"Output Current","value":"500mA"}|',
        '{"type":"ATTR","ticket":18,"id":"a9"}||{"parentId":"c_u1","key":"JLCPCB Part Class","value":"Basic Part"}|',
    ]
    (proj / "sch" / "Schematic1" / "p1.esch2").write_text("\n".join(esch_lines) + "\n", encoding="utf-8")

    epcb_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pcb1"}|',
        '{"type":"COMPONENT","ticket":2,"id":"p_u1"}||{"x":1000,"y":1000,"angle":0,"layerId":1,"attrs":{"Unique ID":"gge10"}}|',
        '{"type":"ATTR","ticket":3,"id":"pa1"}||{"parentId":"p_u1","key":"Designator","value":"U1"}|',
        '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"1\\",\\"e1\\"]"}||{"padNet":"5V"}|',
        '{"type":"PAD_NET","ticket":5,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"2\\",\\"e2\\"]"}||{"padNet":"GND"}|',
        '{"type":"PAD_NET","ticket":6,"id":"[\\"PAD_NET\\",\\"p_u1\\",\\"5\\",\\"e3\\"]"}||{"padNet":"3V3"}|',
    ]
    (proj / "pcb" / "pcb1.epcb2").write_text("\n".join(epcb_lines) + "\n", encoding="utf-8")
    return eprj3


class TestRegistryAndComposer(unittest.TestCase):
    def test_decompose_and_multi_module_fusion_dry_run(self) -> None:
        reqs = decompose_requirements("我要做一个24V输入，输出5V 2A降压和3.3V稳压的控制板")
        types = [r.module_type for r in reqs]
        self.assertIn("buck_converter", types)
        self.assertIn("ldo_regulator", types)
        self.assertIn("mcu_core", types)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            reg_dir = tmp_path / "registry"
            pkg_root = tmp_path / "packages"

            buck_eprj3 = _build_buck_eprj3(tmp_path / "src_buck")
            ldo_eprj3 = _build_ldo_eprj3(tmp_path / "src_ldo")

            register_eprj3_project(buck_eprj3, reg_dir, pkg_root, license_name="MIT")
            register_eprj3_project(ldo_eprj3, reg_dir, pkg_root, license_name="MIT")

            # Search confirms Buck passes 24V / 2A check while 6V LDO is filtered out for 24V
            high_v = search_registry(reg_dir, min_vin_v=24.0, target_vout_v=5.0, min_iout_a=2.0)
            self.assertEqual(len(high_v), 1)
            self.assertEqual(high_v[0]["entry"]["module_type"], "buck_converter")

            # Compose multi-module fusion plan with auto-chained 24V -> 5V -> 3.3V power rails
            plan = compose_fusion_plan(
                "我要做一个24V输入，输出5V 2A降压和3.3V稳压电源板",
                registry_dir=reg_dir,
                online_oshwhub=False,
            )
            self.assertEqual(len(plan.steps), 2)
            self.assertTrue(all(s.status == "matched" for s in plan.steps))
            # Verify Buck VOUT (SYS_5V) automatically chains into LDO VIN (SYS_5V)
            buck_step, ldo_step = plan.steps[0], plan.steps[1]
            self.assertEqual(buck_step.port_overrides.get("5V"), "SYS_5V")
            self.assertEqual(ldo_step.port_overrides.get("5V"), "SYS_5V")
            self.assertEqual(ldo_step.port_overrides.get("3V3"), "SYS_3V3")

            md = render_fusion_plan_markdown(plan)
            self.assertIn("CircuitPkg 开源融合架构方案书", md)
            self.assertIn("SYS_5V", md)

            # Dry-run multi-module fusion execution into a target `.eprj3`
            tgt_eprj3 = _build_ldo_eprj3(tmp_path / "target_board")
            exec_res = execute_fusion_plan(plan, tgt_eprj3, dry_run=True)
            self.assertTrue(exec_res["ok"])
            self.assertEqual(exec_res["executed_steps"], 2)


if __name__ == "__main__":
    unittest.main()
