"""Open-source subcircuit discovery, net-graph clustering, and PCB golden relative layout extraction."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from circuitpkg.eprj3.models import CircuitIR, ComponentIR

MIL_TO_MM = 0.0254
_BUCK_PIN_RE = re.compile(r"\b(SW|PH|LX|FB|VFB|VSENSE)\b", re.IGNORECASE)


@dataclass(slots=True)
class ModuleCandidate:
    core_designator: str
    module_type: str
    mpn: str
    lcsc_part: str | None
    footprint: str | None
    description: str | None
    peripheral_count: int
    power_nets: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RelativePcbItem:
    designator: str
    dx_mil: float
    dy_mil: float
    dx_mm: float
    dy_mm: float
    distance_mm: float
    angle: float
    layer_id: int
    role: str


@dataclass(slots=True)
class ExtractedModule:
    module_id: str
    module_type: str
    source_project: str
    core_designator: str
    components: list[ComponentIR]
    internal_nets: list[str]
    external_ports: list[str]
    pcb_relative_layout: list[RelativePcbItem]
    pcb_bbox_mm: dict[str, float] | None = None


def classify_component_module(comp: ComponentIR) -> str:
    """Classify an IC or key power/connector component into a hardware module archetype."""
    meta_blob = " ".join(
        filter(None, [comp.manufacturer_part, comp.description, " ".join(comp.specs.values())])
    ).upper()
    pin_blob = " ".join(comp.pin_names.values()).upper()

    # Check explicit MCU / Sensor / LED driver first to avoid false matches on SWDIO / BOOT0 pins
    if any(k in meta_blob for k in ("MCU", "STM32", "CH32", "ESP32", "GD32", "RP2040", "RISC-V", "微控制器", "单片机")):
        return "mcu_core"
    if any(k in meta_blob for k in ("HT16K33", "LED驱动", "TM16", "WS2812")):
        return "led_driver"
    if any(k in meta_blob for k in ("IMU", "LSM6", "MPU6050", "BMI", "传感器", "SENSOR", "ADC", "INA226")):
        return "sensor_module"
    if any(k in meta_blob for k in ("CH224", "TP4056", "IP53", "BQ25", "CHARG", "充电", "USB-C", "TYPE-C")):
        return "usb_c_or_charger"
    if any(k in meta_blob for k in ("TPS54", "MP23", "MP15", "SY8", "SY83", "LM2596", "XL40", "BUCK", "降压")) or (
        _BUCK_PIN_RE.search(pin_blob) and any(k in pin_blob for k in ("SW", "PH", "LX"))
    ):
        return "buck_converter"
    if any(k in meta_blob for k in ("LDO", "ME6211", "AMS1117", "XC6206", "RT9013", "DROPOUT", "低压差", "稳压")):
        return "ldo_regulator"
    if comp.designator.upper().startswith("J") and any("CC" in p.upper() or "VBUS" in p.upper() for p in comp.nets.values()):
        return "usb_c_or_charger"
    return "generic_ic"


def list_modules(ir: CircuitIR) -> list[ModuleCandidate]:
    """Discover extractable functional subcircuit cores in a parsed `CircuitIR`."""
    candidates: list[ModuleCandidate] = []
    ground_nets = {r.net_name for r in ir.power_rails if r.kind == "ground"}
    power_nets = {r.net_name for r in ir.power_rails if r.kind == "power"}

    for des, comp in sorted(ir.components.items()):
        if not comp.add_into_bom:
            continue
        is_ic = des.upper().startswith("U")
        is_usbc = des.upper().startswith("J") and any(
            "VBUS" in n.upper() or "CC1" in n.upper() for n in comp.nets.values()
        )
        if not (is_ic or is_usbc):
            continue

        mtype = classify_component_module(comp)
        extracted = extract_subcircuit(ir, des, max_hops=1)
        p_nets = sorted({n for n in comp.nets.values() if n in power_nets or n in ground_nets})
        candidates.append(
            ModuleCandidate(
                core_designator=des,
                module_type=mtype,
                mpn=comp.manufacturer_part or comp.value or des,
                lcsc_part=comp.lcsc_part,
                footprint=comp.footprint,
                description=comp.description,
                peripheral_count=max(0, len(extracted.components) - 1),
                power_nets=p_nets,
            )
        )
    return candidates


def resolve_module_seed(ir: CircuitIR, query: str) -> str:
    """Match a `--module` query by exact designator (`U4`), MPN substring (`ME6211`), or archetype (`ldo`/`buck`)."""
    q = query.strip()
    if q in ir.components:
        return q
    q_up = q.upper()
    for des in ir.components:
        if des.upper() == q_up:
            return des

    candidates = list_modules(ir)
    for c in candidates:
        if q_up in (c.mpn or "").upper() or q_up in c.module_type.upper() or q_up in (c.description or "").upper():
            return c.core_designator
    raise KeyError(f"在工程 `{ir.project_name}` 中未找到匹配 `{query}` 的核心模块。可用候选: {[c.core_designator + ':' + c.module_type for c in candidates]}")


def extract_subcircuit(ir: CircuitIR, core_designator: str, max_hops: int = 2) -> ExtractedModule:
    """Extract the core IC + surrounding passive/protection peripherals and normalized PCB relative layout."""
    if core_designator not in ir.components:
        raise KeyError(f"未找到核心器件: {core_designator}")

    core = ir.components[core_designator]
    mtype = classify_component_module(core)
    ground_nets = {r.net_name for r in ir.power_rails if r.kind == "ground"}
    power_nets = {r.net_name for r in ir.power_rails if r.kind == "power"}
    global_nets = ground_nets | power_nets

    selected: set[str] = {core_designator}
    core_nets = set(core.nets.values())

    # 1. Include all 1-hop passive/discrete neighbors on non-GND core nets (and local decoupling caps on core's power rails)
    frontier_nets = set(core_nets - ground_nets)
    visited_nets: set[str] = set()

    for hop in range(max_hops):
        next_nets: set[str] = set()
        for net_name in list(frontier_nets):
            if net_name in visited_nets:
                continue
            visited_nets.add(net_name)
            pin_refs = ir.nets.get(net_name, [])
            is_shared_rail = net_name in global_nets

            for pin_ref in pin_refs:
                other_des = pin_ref.split(".", 1)[0]
                if other_des in selected or other_des not in ir.components:
                    continue
                other = ir.components[other_des]
                is_passive = _is_passive_or_discrete(other_des)

                if is_shared_rail:
                    # On shared power rails (e.g. 5V / 3V3), only pull in nearby decoupling caps / fuses / inductors
                    if is_passive and _is_local_to_core(ir, core, other, net_name, ground_nets):
                        selected.add(other_des)
                else:
                    # On dedicated signal/SW/FB/BOOT/CC/PROG nets, pull in connected passives & small helpers
                    if is_passive:
                        selected.add(other_des)
                        is_inductor = "".join(ch for ch in other_des.upper() if ch.isalpha()) == "L"
                        for n in other.nets.values():
                            if n in ground_nets or n in visited_nets:
                                continue
                            # Power inductor on SW/PH bridges into the regulated output rail -> inspect local output caps
                            if n not in global_nets or is_inductor:
                                next_nets.add(n)
        frontier_nets = next_nets

    selected_comps = [ir.components[d] for d in sorted(selected, key=lambda d: (0 if d == core_designator else 1, d))]

    # Split internal vs external nets
    internal_nets: list[str] = []
    external_ports: list[str] = []
    touched_nets = sorted({n for c in selected_comps for n in c.nets.values()})
    for net_name in touched_nets:
        all_connected = {ref.split(".", 1)[0] for ref in ir.nets.get(net_name, [])}
        if net_name in global_nets or not all_connected.issubset(selected):
            external_ports.append(net_name)
        else:
            internal_nets.append(net_name)

    pcb_rel, bbox = _compute_relative_pcb_layout(core, selected_comps)
    slug = f"{mtype}_{core_designator.lower()}_{(core.manufacturer_part or 'part').lower()}".replace(" ", "_")
    slug = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in slug)

    return ExtractedModule(
        module_id=slug,
        module_type=mtype,
        source_project=ir.project_name,
        core_designator=core_designator,
        components=selected_comps,
        internal_nets=internal_nets,
        external_ports=external_ports,
        pcb_relative_layout=pcb_rel,
        pcb_bbox_mm=bbox,
    )


def _is_passive_or_discrete(designator: str) -> bool:
    prefix = "".join(ch for ch in designator.upper() if ch.isalpha())
    return prefix in {"R", "C", "L", "D", "F", "FB", "Q", "Y", "X", "TVS", "LED", "SW", "BT"}


def _is_local_to_core(
    ir: CircuitIR,
    core: ComponentIR,
    other: ComponentIR,
    shared_net: str,
    ground_nets: set[str],
) -> bool:
    """Heuristic: a passive on a shared power rail belongs to this core if it is closer to this IC than to other ICs."""
    prefix = "".join(ch for ch in other.designator.upper() if ch.isalpha())
    other_nets = set(other.nets.values())

    if prefix in {"F", "FB", "L"}:
        return True

    if prefix == "C" and (other_nets & ground_nets):
        if core.pcb and other.pcb:
            dist_self = math.hypot(other.pcb.x - core.pcb.x, other.pcb.y - core.pcb.y) * MIL_TO_MM
            if dist_self > 12.0:
                return False
            # Ensure no other IC on the same shared rail is significantly closer to this capacitor
            for ref in ir.nets.get(shared_net, []):
                peer_des = ref.split(".", 1)[0]
                if peer_des == core.designator or not peer_des.upper().startswith("U"):
                    continue
                peer = ir.components.get(peer_des)
                if peer and peer.pcb:
                    dist_peer = math.hypot(other.pcb.x - peer.pcb.x, other.pcb.y - peer.pcb.y) * MIL_TO_MM
                    if dist_peer + 1.0 < dist_self:
                        return False
            return True
        if core.sch_x is not None and other.sch_x is not None and core.sch_y is not None and other.sch_y is not None:
            return math.hypot(other.sch_x - core.sch_x, other.sch_y - core.sch_y) <= 220.0
        return True

    if prefix == "R":
        core_non_global = {n for n in core.nets.values() if n != shared_net and n not in ground_nets}
        return bool(other_nets & core_non_global)

    return False


def _compute_relative_pcb_layout(
    core: ComponentIR,
    comps: list[ComponentIR],
) -> tuple[list[RelativePcbItem], dict[str, float] | None]:
    if not core.pcb:
        return [], None

    cx, cy = core.pcb.x, core.pcb.y
    items: list[RelativePcbItem] = []
    xs: list[float] = []
    ys: list[float] = []

    for comp in comps:
        if not comp.pcb:
            continue
        dx_mil = round(comp.pcb.x - cx, 2)
        dy_mil = round(comp.pcb.y - cy, 2)
        dx_mm = round(dx_mil * MIL_TO_MM, 3)
        dy_mm = round(dy_mil * MIL_TO_MM, 3)
        dist_mm = round(math.hypot(dx_mm, dy_mm), 3)
        xs.append(dx_mm)
        ys.append(dy_mm)
        role = "core" if comp.designator == core.designator else _guess_role(comp)
        items.append(
            RelativePcbItem(
                designator=comp.designator,
                dx_mil=dx_mil,
                dy_mil=dy_mil,
                dx_mm=dx_mm,
                dy_mm=dy_mm,
                distance_mm=dist_mm,
                angle=comp.pcb.angle,
                layer_id=comp.pcb.layer_id,
                role=role,
            )
        )

    bbox = None
    if xs and ys:
        bbox = {
            "min_x_mm": round(min(xs), 3),
            "max_x_mm": round(max(xs), 3),
            "min_y_mm": round(min(ys), 3),
            "max_y_mm": round(max(ys), 3),
            "width_mm": round(max(xs) - min(xs), 3),
            "height_mm": round(max(ys) - min(ys), 3),
        }
    return items, bbox


def _guess_role(comp: ComponentIR) -> str:
    prefix = "".join(ch for ch in comp.designator.upper() if ch.isalpha())
    return {
        "C": "capacitor",
        "R": "resistor",
        "L": "inductor",
        "D": "diode",
        "F": "fuse",
        "FB": "ferrite_bead",
        "Y": "crystal",
        "Q": "mosfet_or_bjt",
    }.get(prefix, "peripheral")
