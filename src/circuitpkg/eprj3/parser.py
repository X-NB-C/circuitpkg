"""Zero-dependency parser for EasyEDA Pro `.eprj3` folder-based projects."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator

from circuitpkg.eprj3.models import (
    CircuitIR,
    ComponentIR,
    PcbPlacementIR,
    PowerRailIR,
    RawRecord,
)

_SPEC_KEYS = {
    "Voltage - Supply",
    "Output Voltage",
    "Output Current",
    "Voltage Dropout",
    "Operating Temperature",
    "Interface",
    "CPU Core",
    "CPU Maximum Speed",
    "Power Supply Rejection Ratio (PSRR)",
    "Resistance",
    "Capacitance",
    "Voltage Rated",
    "Inductance",
    "Current Rating",
    "Tolerance",
    "Power(Watts)",
    "Switching Frequency",
    "Reference Voltage",
}

_GROUND_PATTERNS = re.compile(r"^(A?D?P?GND\d*|VSS\d*|PGND\d*|AGND\d*|DGND\d*|COM|0V)$", re.IGNORECASE)
_POWER_VOLTAGE_PATTERNS = [
    (re.compile(r"(?:^|[^A-Z0-9])(\d+)V(\d+)(?:[^A-Z0-9]|$)", re.IGNORECASE), lambda m: float(f"{m.group(1)}.{m.group(2)}")),
    (re.compile(r"(?:^|[^A-Z0-9])(\d+(?:\.\d+)?)V(?:[^A-Z0-9]|$)", re.IGNORECASE), lambda m: float(m.group(1))),
]
_POWER_KEYWORDS = re.compile(r"^(VBUS|VIN|VCC|VDD|VDDA|VBAT|VSYS|VOUT|VREG|PWR|\+\d|-\d)", re.IGNORECASE)


def iter_records(file_path: Path) -> Iterator[RawRecord]:
    """Stream pipe-delimited EasyEDA Pro `.esch2` / `.epcb2` / `.epan2` records."""
    cur_doc: str | None = None
    cur_uuid: str | None = None
    text = file_path.read_text(encoding="utf-8", errors="replace")
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("||", 1)
        try:
            head = json.loads(parts[0])
        except json.JSONDecodeError:
            continue

        payload_raw = parts[1].rstrip("|") if len(parts) > 1 else ""
        is_tombstone = payload_raw == ""
        payload: dict[str, Any] | None = None
        if not is_tombstone:
            try:
                parsed = json.loads(payload_raw)
                if isinstance(parsed, dict):
                    payload = parsed
            except json.JSONDecodeError:
                continue

        rec_type = str(head.get("type", ""))
        if rec_type == "DOCHEAD" and payload:
            cur_doc = payload.get("docType")
            cur_uuid = payload.get("uuid")

        yield RawRecord(
            line_no=line_no,
            doc_type=cur_doc,
            doc_uuid=cur_uuid,
            record_type=rec_type,
            record_id=head.get("id"),
            ticket=head.get("ticket"),
            payload=payload,
            is_tombstone=is_tombstone,
        )


def resolve_eprj3_path(path: str | Path) -> tuple[Path, Path]:
    """Return `(project_root, eprj3_file)` from either a folder or `.eprj3` file path.

    Strips accidental surrounding quotes (e.g. from Windows Explorer 'Copy as path').
    """
    raw = str(path).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    p = Path(raw).resolve()
    if p.is_file() and p.suffix.lower() == ".eprj3":
        return p.parent, p
    if p.is_dir():
        matches = sorted(p.glob("*.eprj3"))
        if not matches:
            raise FileNotFoundError(f"目录中未找到 `.eprj3` 工程索引文件: {p}")
        return p, matches[0]
    raise FileNotFoundError(f"无效的 `.eprj3` 工程路径: {p}")


def parse_eprj3(path: str | Path) -> CircuitIR:
    """Parse an `.eprj3` folder project into a unified `CircuitIR`."""
    project_root, eprj3_file = resolve_eprj3_path(path)
    meta = json.loads(eprj3_file.read_text(encoding="utf-8"))

    sch_files = sorted(str(f) for f in (project_root / "sch").rglob("*.esch2")) if (project_root / "sch").exists() else []
    pcb_files = sorted(str(f) for f in (project_root / "pcb").rglob("*.epcb2")) if (project_root / "pcb").exists() else []

    ir = CircuitIR(
        project_name=str(meta.get("name") or project_root.name),
        project_root=str(project_root),
        eprj3_file=str(eprj3_file),
        description=str(meta.get("content") or ""),
        schematic_files=sch_files,
        pcb_files=pcb_files,
    )

    if not str(project_root).isascii() or " " in str(project_root):
        ir.warnings.append(
            f"工程路径包含中文或空格（{project_root}），`lceda-pro` CLI 写入操作建议移至纯英文无空格短路径。"
        )

    by_unique_id: dict[str, ComponentIR] = {}
    symbol_pins: dict[str, dict[str, str]] = {}
    device_meta: dict[str, dict[str, Any]] = {}

    for sf in sch_files:
        _parse_schematic_file(Path(sf), ir, by_unique_id, symbol_pins, device_meta)

    for pf in pcb_files:
        _parse_pcb_file(Path(pf), ir, by_unique_id, symbol_pins, device_meta)

    # Backfill pin names for all components using collected SYMBOL documents
    for comp in ir.components.values():
        if comp.symbol_uuid and comp.symbol_uuid in symbol_pins and not comp.pin_names:
            comp.pin_names = dict(symbol_pins[comp.symbol_uuid])

    ir.power_rails = _detect_power_rails(ir.nets)
    return ir


def _collect_device_meta(records: list[RawRecord], device_meta: dict[str, dict[str, Any]]) -> None:
    """Extract embedded `DEVICE` META attributes (used heavily by converted/legacy OSHWHub `.eprj3` projects)."""
    for rec in records:
        if rec.doc_type != "DEVICE" or not rec.doc_uuid or rec.is_tombstone or not rec.payload:
            continue
        if rec.record_type == "META":
            attrs = dict(rec.payload.get("attributes") or {})
            if rec.payload.get("title") and "DeviceTitle" not in attrs:
                attrs["DeviceTitle"] = rec.payload.get("title")
            if rec.payload.get("description") and not attrs.get("Description"):
                attrs["Description"] = rec.payload.get("description")
            device_meta[rec.doc_uuid] = attrs


def _collect_symbol_pins(records: list[RawRecord], symbol_pins: dict[str, dict[str, str]]) -> None:
    """Extract `{pin_number: pin_name}` maps from embedded `SYMBOL` sub-documents."""
    pin_attrs: dict[tuple[str, str], dict[str, str]] = {}
    for rec in records:
        if rec.doc_type != "SYMBOL" or not rec.doc_uuid or rec.is_tombstone or not rec.payload:
            continue
        if rec.record_type == "ATTR":
            pid = rec.payload.get("parentId")
            key = rec.payload.get("key")
            val = rec.payload.get("value")
            if pid and key in ("Pin Name", "Pin Number") and val is not None:
                pin_attrs.setdefault((rec.doc_uuid, str(pid)), {})[str(key)] = str(val).strip()

    for (sym_uuid, _pin_id), kv in pin_attrs.items():
        pnum = kv.get("Pin Number")
        pname = kv.get("Pin Name")
        if pnum and pname:
            symbol_pins.setdefault(sym_uuid, {})[pnum] = pname


def _parse_schematic_file(
    esch_path: Path,
    ir: CircuitIR,
    by_unique_id: dict[str, ComponentIR],
    symbol_pins: dict[str, dict[str, str]],
    device_meta: dict[str, dict[str, Any]],
) -> None:
    records = list(iter_records(esch_path))
    _collect_symbol_pins(records, symbol_pins)
    _collect_device_meta(records, device_meta)

    raw_comps: dict[str, dict[str, Any]] = {}
    comp_attrs: dict[str, dict[str, Any]] = {}

    for rec in records:
        if rec.doc_type != "SCH_PAGE" or rec.is_tombstone or not rec.payload:
            continue
        if rec.record_type == "COMPONENT" and rec.record_id:
            raw_comps[rec.record_id] = rec.payload
        elif rec.record_type == "ATTR":
            pid = rec.payload.get("parentId")
            key = rec.payload.get("key")
            if pid and key:
                comp_attrs.setdefault(str(pid), {})[str(key)] = rec.payload.get("value")

    for cid, payload in raw_comps.items():
        page_attrs = comp_attrs.get(cid, {})
        dev_uuid = _clean_str(page_attrs.get("Device"))
        # Merge embedded DEVICE metadata beneath page-level ATTR overrides
        attrs: dict[str, Any] = {}
        if dev_uuid and dev_uuid in device_meta:
            attrs.update(device_meta[dev_uuid])
        for k, v in page_attrs.items():
            if v is not None and v != "":
                attrs[k] = v

        designator = str(attrs.get("Designator") or "").strip()
        if not designator:
            continue
        dev_name_raw = str((payload.get("attrs") or {}).get("DeviceName") or "")
        if "Drawing-Symbol" in dev_name_raw or designator.startswith("Drawing"):
            continue

        add_bom = str(attrs.get("Add into BOM") or "yes").lower() != "no"
        specs = {k: str(v) for k, v in attrs.items() if k in _SPEC_KEYS and v not in (None, "", "-")}
        sym_uuid = _clean_str(attrs.get("Symbol"))

        value = (
            _clean_str(attrs.get("Value"))
            or _clean_str(attrs.get("Resistance"))
            or _clean_str(attrs.get("Capacitance"))
            or _clean_str(attrs.get("Inductance"))
        )
        mpn = _clean_str(attrs.get("Manufacturer Part")) or _clean_str(attrs.get("DeviceTitle"))
        comp = ComponentIR(
            designator=designator,
            sch_id=cid,
            symbol_uuid=sym_uuid,
            unique_id=_clean_str(attrs.get("Unique ID")),
            sheet_file=str(esch_path),
            sch_x=_to_float(payload.get("x")),
            sch_y=_to_float(payload.get("y")),
            sch_rotation=_to_float(payload.get("rotation")),
            value=value,
            manufacturer=_clean_str(attrs.get("Manufacturer")),
            manufacturer_part=mpn,
            lcsc_part=_clean_str(attrs.get("Supplier Part")),
            jlcpcb_part_class=_clean_str(attrs.get("JLCPCB Part Class")),
            footprint=_clean_str(attrs.get("Supplier Footprint")) or _clean_str(attrs.get("Footprint Name")) or _clean_str(attrs.get("Footprint")),
            datasheet=_clean_str(attrs.get("Datasheet")),
            description=_clean_str(attrs.get("LCSC Part Name")) or _clean_str(attrs.get("Description")),
            add_into_bom=add_bom,
            specs=specs,
            pin_names=dict(symbol_pins.get(sym_uuid, {})) if sym_uuid else {},
        )

        if designator in ir.components:
            existing = ir.components[designator]
            if not existing.lcsc_part and comp.lcsc_part:
                existing.lcsc_part = comp.lcsc_part
            if not existing.symbol_uuid and comp.symbol_uuid:
                existing.symbol_uuid = comp.symbol_uuid
            existing.specs.update(comp.specs)
            existing.pin_names.update(comp.pin_names)
        else:
            ir.components[designator] = comp
            if comp.unique_id:
                by_unique_id[comp.unique_id] = comp


def _parse_pcb_file(
    epcb_path: Path,
    ir: CircuitIR,
    by_unique_id: dict[str, ComponentIR],
    symbol_pins: dict[str, dict[str, str]],
    device_meta: dict[str, dict[str, Any]],
) -> None:
    records = list(iter_records(epcb_path))
    _collect_symbol_pins(records, symbol_pins)
    _collect_device_meta(records, device_meta)

    pcb_comps: dict[str, dict[str, Any]] = {}
    pcb_attrs: dict[str, dict[str, Any]] = {}
    pad_nets: dict[str, dict[str, str]] = {}

    for rec in records:
        if rec.doc_type != "PCB" or rec.is_tombstone or not rec.payload:
            continue
        if rec.record_type == "COMPONENT" and rec.record_id:
            pcb_comps[rec.record_id] = rec.payload
        elif rec.record_type == "ATTR":
            pid = rec.payload.get("parentId")
            key = rec.payload.get("key")
            if pid and key:
                pcb_attrs.setdefault(str(pid), {})[str(key)] = rec.payload.get("value")
        elif rec.record_type == "PAD_NET" and rec.record_id:
            try:
                key_arr = json.loads(rec.record_id)
            except json.JSONDecodeError:
                continue
            if isinstance(key_arr, list) and len(key_arr) >= 3:
                comp_pcb_id = str(key_arr[1])
                pad_num = str(key_arr[2])
                net_name = str(rec.payload.get("padNet") or "").strip()
                if net_name:
                    pad_nets.setdefault(comp_pcb_id, {})[pad_num] = net_name

    for pcb_id, payload in pcb_comps.items():
        attrs = pcb_attrs.get(pcb_id, {})
        inline_attrs = payload.get("attrs") or {}
        designator = _clean_str(attrs.get("Designator"))
        unique_id = _clean_str(inline_attrs.get("Unique ID"))

        comp = (by_unique_id.get(unique_id) if unique_id else None) or (
            ir.components.get(designator) if designator else None
        )
        if comp is None:
            if not designator:
                continue
            comp = ComponentIR(
                designator=designator,
                unique_id=unique_id,
                add_into_bom=False,
            )
            ir.components[designator] = comp

        comp_pad_nets = pad_nets.get(pcb_id, {})
        comp.pcb = PcbPlacementIR(
            pcb_file=str(epcb_path),
            pcb_id=pcb_id,
            x=_to_float(payload.get("x")) or 0.0,
            y=_to_float(payload.get("y")) or 0.0,
            angle=_to_float(payload.get("angle")) or 0.0,
            layer_id=int(payload.get("layerId") or 1),
            pad_nets=comp_pad_nets,
        )

        for pad_num, net_name in comp_pad_nets.items():
            pin_ref = f"{comp.designator}.{pad_num}"
            net_list = ir.nets.setdefault(net_name, [])
            if pin_ref not in net_list:
                net_list.append(pin_ref)


def _detect_power_rails(nets: dict[str, list[str]]) -> list[PowerRailIR]:
    rails: list[PowerRailIR] = []
    for net_name, pins in sorted(nets.items()):
        comps = sorted({p.split(".", 1)[0] for p in pins})
        if _GROUND_PATTERNS.match(net_name):
            rails.append(PowerRailIR(net_name=net_name, kind="ground", nominal_voltage=0.0, connected_components=comps))
            continue

        voltage = _extract_voltage(net_name)
        if voltage is not None or _POWER_KEYWORDS.match(net_name):
            rails.append(
                PowerRailIR(net_name=net_name, kind="power", nominal_voltage=voltage, connected_components=comps)
            )
    return rails


def _extract_voltage(net_name: str) -> float | None:
    sign = -1.0 if net_name.strip().startswith("-") or net_name.upper().startswith("NEG_") else 1.0
    for pattern, parser in _POWER_VOLTAGE_PATTERNS:
        match = pattern.search(net_name)
        if match:
            try:
                return sign * parser(match)
            except ValueError:
                continue
    if net_name.upper() in {"VBUS", "USB_5V"}:
        return 5.0
    return None


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s and s != "-" else None


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None
