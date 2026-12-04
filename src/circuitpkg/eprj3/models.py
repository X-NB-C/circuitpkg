"""Typed Intermediate Representation (CircuitIR) for EasyEDA Pro `.eprj3` projects."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class RawRecord:
    line_no: int
    doc_type: str | None
    doc_uuid: str | None
    record_type: str
    record_id: str | None
    ticket: int | None
    payload: dict[str, Any] | None
    is_tombstone: bool = False


@dataclass(slots=True)
class PcbPlacementIR:
    pcb_file: str
    pcb_id: str
    x: float
    y: float
    angle: float
    layer_id: int
    pad_nets: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class ComponentIR:
    designator: str
    sch_id: str | None = None
    symbol_uuid: str | None = None
    unique_id: str | None = None
    sheet_file: str | None = None
    sch_x: float | None = None
    sch_y: float | None = None
    sch_rotation: float | None = None
    value: str | None = None
    manufacturer: str | None = None
    manufacturer_part: str | None = None
    lcsc_part: str | None = None
    jlcpcb_part_class: str | None = None
    footprint: str | None = None
    datasheet: str | None = None
    description: str | None = None
    add_into_bom: bool = True
    specs: dict[str, str] = field(default_factory=dict)
    pin_names: dict[str, str] = field(default_factory=dict)  # pin_number -> pin_name
    sch_pin_nets: dict[str, str] = field(default_factory=dict)  # fallback nets if no PCB
    pcb: PcbPlacementIR | None = None

    @property
    def nets(self) -> dict[str, str]:
        if self.pcb and self.pcb.pad_nets:
            return self.pcb.pad_nets
        return self.sch_pin_nets


@dataclass(slots=True)
class PowerRailIR:
    net_name: str
    kind: str  # "ground" | "power"
    nominal_voltage: float | None
    connected_components: list[str] = field(default_factory=list)


@dataclass(slots=True)
class CircuitIR:
    project_name: str
    project_root: str
    eprj3_file: str
    description: str = ""
    schematic_files: list[str] = field(default_factory=list)
    pcb_files: list[str] = field(default_factory=list)
    components: dict[str, ComponentIR] = field(default_factory=dict)
    nets: dict[str, list[str]] = field(default_factory=dict)  # net_name -> ["U1.1", "C3.2"]
    power_rails: list[PowerRailIR] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        bom_comps = [c for c in self.components.values() if c.add_into_bom]
        lcsc_count = sum(1 for c in bom_comps if c.lcsc_part)
        extended_parts = sorted(
            {
                f"{c.designator}({c.manufacturer_part or c.value or '?'} / {c.lcsc_part})"
                for c in bom_comps
                if c.jlcpcb_part_class and "extended" in c.jlcpcb_part_class.lower()
            }
        )
        ics = sorted(
            [
                {
                    "designator": c.designator,
                    "mpn": c.manufacturer_part,
                    "lcsc": c.lcsc_part,
                    "part_class": c.jlcpcb_part_class,
                    "footprint": c.footprint,
                    "datasheet": c.datasheet,
                    "pins_known": len(c.pin_names),
                    "nets_count": len(c.nets),
                }
                for c in bom_comps
                if c.designator.upper().startswith("U")
            ],
            key=lambda x: x["designator"],
        )
        return {
            "project_name": self.project_name,
            "project_root": self.project_root,
            "description": self.description,
            "schematic_files_count": len(self.schematic_files),
            "pcb_files_count": len(self.pcb_files),
            "total_components": len(self.components),
            "bom_components": len(bom_comps),
            "components_with_lcsc": lcsc_count,
            "total_nets": len(self.nets),
            "power_rails": [asdict(r) for r in self.power_rails],
            "ic_summary": ics,
            "extended_parts_sample": extended_parts[:20],
            "warnings": self.warnings,
        }
