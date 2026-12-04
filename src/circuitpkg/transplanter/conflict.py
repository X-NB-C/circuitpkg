"""Deterministic designator collision resolution, net remapping, and PCB anchor transform."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from circuitpkg.eprj3.models import CircuitIR
from circuitpkg.transplanter.calc import RecalcPlan, plan_parametric_recalc

_DES_RE = re.compile(r"^([A-Za-z_]+)(\d+)$")


@dataclass(slots=True)
class TransplantComponentSpec:
    orig_designator: str
    new_designator: str
    value: str | None
    manufacturer_part: str | None
    lcsc_part: str | None
    footprint: str | None
    role: str
    remapped_nets: dict[str, str] = field(default_factory=dict)  # pin_number -> target_net
    sch_x: float = 0.0
    sch_y: float = 0.0
    pcb_target_x_mil: float | None = None
    pcb_target_y_mil: float | None = None
    pcb_angle: float = 0.0
    pcb_layer_id: int = 1
    recalculated: bool = False


@dataclass(slots=True)
class TransplantPlan:
    module_id: str
    target_project: str
    namespace_prefix: str
    designator_map: dict[str, str]
    net_map: dict[str, str]
    pcb_anchor_mil: tuple[float, float]
    recalc_plan: dict[str, Any]
    components: list[TransplantComponentSpec] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def allocate_non_colliding_designator(orig: str, used: set[str]) -> str:
    """Return `orig` if unused; otherwise allocate the next free sequential designator with the same prefix."""
    if orig not in used:
        used.add(orig)
        return orig

    m = _DES_RE.match(orig)
    prefix = m.group(1) if m else orig
    num = int(m.group(2)) if m else 1
    while True:
        cand = f"{prefix}{num}"
        if cand not in used:
            used.add(cand)
            return cand
        num += 1


def pick_safe_pcb_anchor(ir: CircuitIR, margin_mil: float = 600.0) -> tuple[float, float]:
    """Choose a non-overlapping PCB anchor to the right of existing components (in mil)."""
    xs = [c.pcb.x for c in ir.components.values() if c.pcb is not None]
    ys = [c.pcb.y for c in ir.components.values() if c.pcb is not None]
    if not xs or not ys:
        return (2000.0, 2000.0)
    return (round(max(xs) + margin_mil, 2), round(sum(ys) / len(ys), 2))


def pick_unique_namespace(ir: CircuitIR, base: str = "CPKG") -> str:
    existing_nets = set(ir.nets.keys())
    idx = 1
    while True:
        prefix = f"{base}{idx}"
        if not any(n.startswith(f"{prefix}_") for n in existing_nets):
            return prefix
        idx += 1


def build_transplant_plan(
    package_dir: str | Path,
    target_ir: CircuitIR,
    param_overrides: dict[str, str] | None = None,
    port_overrides: dict[str, str] | None = None,
    series: str = "E96",
    anchor_mil: tuple[float, float] | None = None,
) -> TransplantPlan:
    """Build a complete, zero-collision transplant plan from a `.hwpm` package into `target_ir`."""
    pkg = Path(package_dir).resolve()
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    subcircuit = json.loads((pkg / "schematic_subcircuit.json").read_text(encoding="utf-8"))
    pcb_layout_path = pkg / "pcb_relative_layout.json"
    pcb_layout = json.loads(pcb_layout_path.read_text(encoding="utf-8")) if pcb_layout_path.exists() else {}

    # 1. Run deterministic electrical safety bounds & parametric recalculation
    recalc: RecalcPlan = plan_parametric_recalc(manifest, param_overrides or {}, series=series)
    recalc_by_des = {ch["designator"]: ch for ch in recalc.changes if "designator" in ch}

    # 2. Allocate non-colliding designators
    used_des = set(target_ir.components.keys())
    designator_map: dict[str, str] = {}
    for comp in subcircuit.get("components", []):
        orig_des = str(comp["designator"])
        designator_map[orig_des] = allocate_non_colliding_designator(orig_des, used_des)

    # 3. Build net remapping (external ports honor overrides; internal nets get unique namespace)
    ns_prefix = pick_unique_namespace(target_ir)
    net_map: dict[str, str] = {}
    port_map_in = {k.strip(): v.strip() for k, v in (port_overrides or {}).items()}
    for ext_net in subcircuit.get("external_ports", []):
        net_map[ext_net] = port_map_in.get(ext_net, ext_net)
    for int_net in subcircuit.get("internal_nets", []):
        net_map[int_net] = f"{ns_prefix}_{int_net}"

    # 4. Transform golden PCB relative coordinates around safe target anchor
    anchor_x, anchor_y = anchor_mil if anchor_mil is not None else pick_safe_pcb_anchor(target_ir)
    pcb_rel_by_des = {
        str(item["designator"]): item for item in pcb_layout.get("placements", [])
    }

    # 5. Arrange schematic coordinates cleanly in a readable grid (unit: 10mil, Y up)
    core_des = str(subcircuit.get("core_designator") or "")
    specs: list[TransplantComponentSpec] = []
    warnings = list(recalc.warnings)

    periph_idx = 0
    for comp in subcircuit.get("components", []):
        orig_des = str(comp["designator"])
        new_des = designator_map[orig_des]
        is_core = orig_des == core_des

        if is_core:
            sch_x, sch_y = 400.0, 500.0
        else:
            col = periph_idx % 3
            row = periph_idx // 3
            sch_x = 180.0 + col * 240.0
            sch_y = 320.0 - row * 140.0
            periph_idx += 1

        # Remap every pin net
        remapped_nets: dict[str, str] = {}
        for pin_num, orig_net in (comp.get("nets") or {}).items():
            remapped_nets[str(pin_num)] = net_map.get(orig_net, f"{ns_prefix}_{orig_net}")

        # Apply recalculated value if resistor/component was updated
        val = comp.get("value")
        recalculated = False
        if orig_des in recalc_by_des:
            val = recalc_by_des[orig_des]["new_display"]
            recalculated = True

        pcb_item = pcb_rel_by_des.get(orig_des)
        pcb_tx = round(anchor_x + float(pcb_item["dx_mil"]), 2) if pcb_item else None
        pcb_ty = round(anchor_y + float(pcb_item["dy_mil"]), 2) if pcb_item else None
        pcb_ang = float(pcb_item.get("angle", 0.0)) if pcb_item else 0.0
        pcb_layer = int(pcb_item.get("layer_id", 1)) if pcb_item else 1
        role = str(pcb_item.get("role", "core" if is_core else "peripheral")) if pcb_item else (
            "core" if is_core else "peripheral"
        )

        if not comp.get("lcsc_part"):
            warnings.append(f"器件 {orig_des}→{new_des} 缺少立创 LCSC 料号，实时写入时可能无法从系统库自动放置。")

        specs.append(
            TransplantComponentSpec(
                orig_designator=orig_des,
                new_designator=new_des,
                value=val,
                manufacturer_part=comp.get("manufacturer_part"),
                lcsc_part=comp.get("lcsc_part"),
                footprint=comp.get("footprint"),
                role=role,
                remapped_nets=remapped_nets,
                sch_x=sch_x,
                sch_y=sch_y,
                pcb_target_x_mil=pcb_tx,
                pcb_target_y_mil=pcb_ty,
                pcb_angle=pcb_ang,
                pcb_layer_id=pcb_layer,
                recalculated=recalculated,
            )
        )

    return TransplantPlan(
        module_id=str(manifest.get("module_id") or pkg.name),
        target_project=target_ir.project_name,
        namespace_prefix=ns_prefix,
        designator_map=designator_map,
        net_map=net_map,
        pcb_anchor_mil=(anchor_x, anchor_y),
        recalc_plan=recalc.to_dict(),
        components=specs,
        warnings=warnings,
    )
