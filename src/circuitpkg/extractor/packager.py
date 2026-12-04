"""Package an extracted open-source subcircuit into a portable `.hwpm` directory."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from circuitpkg.eprj3.models import CircuitIR
from circuitpkg.extractor.dissector import dissect_module, render_formula_card_markdown
from circuitpkg.extractor.subcircuit import extract_subcircuit, resolve_module_seed


def build_hwpm_package(
    ir: CircuitIR,
    module_query: str,
    out_dir: str | Path,
) -> dict[str, Any]:
    """Extract, dissect, and save a complete `.hwpm` parametric hardware module package."""
    seed = resolve_module_seed(ir, module_query)
    mod = extract_subcircuit(ir, seed)
    report = dissect_module(ir, mod)

    target = Path(out_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)

    manifest = {
        "schema_version": "0.1.0",
        "package_format": "hwpm",
        "module_id": mod.module_id,
        "module_type": mod.module_type,
        "source_project": mod.source_project,
        "core_designator": mod.core_designator,
        "core_mpn": report.core_mpn,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "component_count": len(mod.components),
        "external_ports": mod.external_ports,
        "internal_nets": mod.internal_nets,
        "electrical_bounds": report.electrical_bounds,
        "tunable_parameters": report.tunable_parameters,
        "cost_notes": report.cost_notes,
        "verification": {
            "status": "unverified_source_extract",
            "badge": None,
        },
    }

    subcircuit_data = {
        "core_designator": mod.core_designator,
        "external_ports": mod.external_ports,
        "internal_nets": mod.internal_nets,
        "components": [
            {
                "designator": c.designator,
                "value": c.value,
                "manufacturer": c.manufacturer,
                "manufacturer_part": c.manufacturer_part,
                "lcsc_part": c.lcsc_part,
                "jlcpcb_part_class": c.jlcpcb_part_class,
                "footprint": c.footprint,
                "datasheet": c.datasheet,
                "specs": c.specs,
                "pin_names": c.pin_names,
                "nets": c.nets,
            }
            for c in mod.components
        ],
    }

    pcb_data = {
        "origin_designator": mod.core_designator,
        "units": {"mil": True, "mm": True},
        "bbox_mm": mod.pcb_bbox_mm,
        "placements": [asdict(item) for item in mod.pcb_relative_layout],
    }

    formula_md = render_formula_card_markdown(mod, report)

    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "schematic_subcircuit.json").write_text(
        json.dumps(subcircuit_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (target / "pcb_relative_layout.json").write_text(
        json.dumps(pcb_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (target / "hil_testplan.json").write_text(
        json.dumps(report.hil_testplan, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (target / "formula_card.md").write_text(formula_md, encoding="utf-8")

    return {
        "out_dir": str(target),
        "module_id": mod.module_id,
        "module_type": mod.module_type,
        "core_designator": mod.core_designator,
        "component_count": len(mod.components),
        "formulas_found": len(report.formulas),
        "files": [
            "manifest.json",
            "schematic_subcircuit.json",
            "pcb_relative_layout.json",
            "hil_testplan.json",
            "formula_card.md",
        ],
    }
