"""Structured local registry (`registry/index.json`) for verified open-source `.hwpm` hardware modules."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.extractor.packager import build_hwpm_package
from circuitpkg.extractor.subcircuit import list_modules


@dataclass(slots=True)
class RegistryEntry:
    module_id: str
    module_type: str
    core_mpn: str
    core_lcsc: str | None
    source_project: str
    package_path: str
    component_count: int
    vin_max_v: float | None = None
    vin_actual_v: float | None = None
    vout_actual_v: float | None = None
    iout_max_a: float | None = None
    tunable_vout: bool = False
    external_ports: list[str] = field(default_factory=list)
    extended_parts_count: int = 0
    verified_badge: str | None = None
    source_url: str | None = None
    author: str | None = None
    license_name: str | None = None
    tags: list[str] = field(default_factory=list)
    registered_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _index_file(registry_dir: Path) -> Path:
    return registry_dir / "index.json"


def load_registry(registry_dir: str | Path) -> list[RegistryEntry]:
    """Load all indexed `.hwpm` module entries from `registry/index.json`."""
    reg_dir = Path(registry_dir).resolve()
    idx_path = _index_file(reg_dir)
    if not idx_path.exists():
        return []
    raw = json.loads(idx_path.read_text(encoding="utf-8"))
    entries: list[RegistryEntry] = []
    for item in raw.get("modules", []):
        entries.append(RegistryEntry(**item))
    return entries


def save_registry(registry_dir: str | Path, entries: list[RegistryEntry]) -> Path:
    reg_dir = Path(registry_dir).resolve()
    reg_dir.mkdir(parents=True, exist_ok=True)
    idx_path = _index_file(reg_dir)
    payload = {
        "schema_version": "0.1.0",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "total_modules": len(entries),
        "modules": [e.to_dict() for e in sorted(entries, key=lambda x: x.module_id)],
    }
    idx_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return idx_path


def register_hwpm_package(
    package_dir: str | Path,
    registry_dir: str | Path,
    source_url: str | None = None,
    author: str | None = None,
    license_name: str | None = None,
    tags: list[str] | None = None,
) -> RegistryEntry:
    """Register an existing `.hwpm` module package directory into `registry/index.json`."""
    pkg = Path(package_dir).resolve()
    reg_dir = Path(registry_dir).resolve()
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    subcircuit = json.loads((pkg / "schematic_subcircuit.json").read_text(encoding="utf-8"))

    bounds = manifest.get("electrical_bounds") or {}
    tunables = manifest.get("tunable_parameters") or []
    comps = subcircuit.get("components") or []
    core_des = manifest.get("core_designator")
    core_comp = next((c for c in comps if c.get("designator") == core_des), {})

    ext_count = sum(
        1
        for c in comps
        if c.get("jlcpcb_part_class") and "extended" in str(c.get("jlcpcb_part_class")).lower()
    )

    try:
        rel_pkg = str(pkg.relative_to(reg_dir.parent)).replace("\\", "/")
    except ValueError:
        rel_pkg = str(pkg).replace("\\", "/")

    entry = RegistryEntry(
        module_id=str(manifest["module_id"]),
        module_type=str(manifest["module_type"]),
        core_mpn=str(manifest.get("core_mpn") or ""),
        core_lcsc=core_comp.get("lcsc_part"),
        source_project=str(manifest.get("source_project") or ""),
        package_path=rel_pkg,
        component_count=int(manifest.get("component_count", len(comps))),
        vin_max_v=bounds.get("vin_max_v"),
        vin_actual_v=bounds.get("vin_actual_v"),
        vout_actual_v=bounds.get("vout_actual_v"),
        iout_max_a=bounds.get("iout_max_a"),
        tunable_vout=any(t.get("name") == "vout" for t in tunables),
        external_ports=list(manifest.get("external_ports") or []),
        extended_parts_count=ext_count,
        verified_badge=(manifest.get("verification") or {}).get("badge"),
        source_url=source_url,
        author=author,
        license_name=license_name,
        tags=list(tags or []),
        registered_at=datetime.now(timezone.utc).isoformat(),
    )

    existing = [e for e in load_registry(reg_dir) if e.module_id != entry.module_id]
    existing.append(entry)
    save_registry(reg_dir, existing)
    return entry


def register_eprj3_project(
    eprj3_path: str | Path,
    registry_dir: str | Path,
    packages_root: str | Path,
    source_url: str | None = None,
    author: str | None = None,
    license_name: str | None = None,
    module_filter: list[str] | None = None,
) -> list[RegistryEntry]:
    """Automatically mine all functional modules from an open-source `.eprj3` and register them."""
    ir = parse_eprj3(eprj3_path)
    candidates = list_modules(ir)
    pkg_root = Path(packages_root).resolve()
    registered: list[RegistryEntry] = []

    filter_up = {f.upper() for f in module_filter} if module_filter else None
    for cand in candidates:
        if filter_up and not (
            cand.core_designator.upper() in filter_up
            or cand.module_type.upper() in filter_up
            or any(f in (cand.mpn or "").upper() for f in filter_up)
        ):
            continue
        out_name = f"{cand.module_type}_{cand.core_designator.lower()}_{(cand.mpn or 'part').lower()}"
        out_name = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in out_name)
        pkg_dir = pkg_root / out_name
        build_hwpm_package(ir, cand.core_designator, pkg_dir)
        entry = register_hwpm_package(
            package_dir=pkg_dir,
            registry_dir=registry_dir,
            source_url=source_url,
            author=author,
            license_name=license_name,
        )
        registered.append(entry)
    return registered


def search_registry(
    registry_dir: str | Path,
    module_type: str | None = None,
    min_vin_v: float | None = None,
    target_vout_v: float | None = None,
    min_iout_a: float | None = None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    """Search and rank indexed mature hardware modules by electrical compatibility, verification, and SMT cost."""
    entries = load_registry(registry_dir)
    q_up = query.strip().upper() if query else None
    scored: list[tuple[float, dict[str, Any]]] = []

    for e in entries:
        if module_type and e.module_type != module_type:
            continue
        if q_up:
            hay = " ".join(
                filter(None, [e.module_id, e.module_type, e.core_mpn, e.core_lcsc, e.source_project, " ".join(e.tags)])
            ).upper()
            if q_up not in hay:
                continue

        # Electrical compatibility evaluation
        reasons: list[str] = []
        compatible = True
        score = 50.0

        if min_vin_v is not None and e.vin_max_v is not None:
            if e.vin_max_v < min_vin_v:
                compatible = False
                reasons.append(f"耐压不足({e.vin_max_v}V < {min_vin_v}V)")
            else:
                margin = e.vin_max_v / max(min_vin_v, 0.1)
                score += min(margin * 8.0, 20.0)
                reasons.append(f"耐压满足({e.vin_max_v}V ≥ {min_vin_v}V)")

        if min_iout_a is not None and e.iout_max_a is not None:
            if e.iout_max_a < min_iout_a:
                compatible = False
                reasons.append(f"电流不足({e.iout_max_a}A < {min_iout_a}A)")
            else:
                score += 15.0
                reasons.append(f"电流满足({e.iout_max_a}A ≥ {min_iout_a}A)")

        if target_vout_v is not None:
            if e.vout_actual_v is not None and abs(e.vout_actual_v - target_vout_v) <= 0.15:
                score += 20.0
                reasons.append(f"原生输出匹配({e.vout_actual_v}V)")
            elif e.tunable_vout:
                score += 16.0
                reasons.append("支持 FB 分压公式重算目标输出电压")
            elif e.module_type in {"ldo_regulator", "buck_converter"}:
                compatible = False
                reasons.append(f"固定输出 {e.vout_actual_v}V 与目标 {target_vout_v}V 不符")

        if not compatible:
            continue

        # Bonus for real-hardware verification and lower SMT extended part cost
        if e.verified_badge:
            score += 25.0
            reasons.append(f"已获实板认证({e.verified_badge})")
        score -= min(e.extended_parts_count * 2.0, 10.0)
        reasons.append(f"扩展库物料 {e.extended_parts_count} 颗")

        scored.append(
            (
                round(score, 2),
                {
                    "score": round(score, 2),
                    "reasons": reasons,
                    "entry": e.to_dict(),
                },
            )
        )

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored]
