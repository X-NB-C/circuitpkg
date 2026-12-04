"""Requirement decomposition, registry matching, power-rail chaining, and multi-module `.eprj3` fusion."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.registry.oshwhub import search_oshwhub_public
from circuitpkg.registry.store import search_registry
from circuitpkg.transplanter.calc import SafetyBoundError, plan_parametric_recalc
from circuitpkg.transplanter.conflict import pick_safe_pcb_anchor
from circuitpkg.transplanter.injector import execute_transplant

_VIN_RE = re.compile(r"(?:输入|Vin|供电)\s*[:：=]?\s*(\d+(?:\.\d+)?)\s*V", re.IGNORECASE)
_BUCK_RE = re.compile(
    r"(?:(\d+(?:\.\d+)?)\s*V\s*(?:转|->|→)\s*)?(\d+(?:\.\d+)?)\s*V(?:\s*[/／]?\s*(\d+(?:\.\d+)?)\s*A)?\s*(?:同步|异步)?\s*(?:Buck|降压|DCDC|DC-DC)",
    re.IGNORECASE,
)
_LDO_RE = re.compile(
    r"(?:(\d+(?:\.\d+)?)\s*V\s*(?:转|->|→)\s*)?(\d+(?:\.\d+)?)\s*V(?:\s*[/／]?\s*(\d+(?:\.\d+)?)\s*(m?A))?\s*(?:LDO|稳压)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class SubRequirement:
    req_id: str
    role: str
    module_type: str
    vin_v: float | None = None
    vout_v: float | None = None
    iout_a: float | None = None
    keywords: list[str] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SelectedModuleStep:
    req_id: str
    role: str
    status: str  # "matched" | "missing"
    module_id: str | None = None
    package_path: str | None = None
    core_mpn: str | None = None
    source_project: str | None = None
    score: float | None = None
    match_reasons: list[str] = field(default_factory=list)
    param_overrides: dict[str, str] = field(default_factory=dict)
    port_overrides: dict[str, str] = field(default_factory=dict)
    recalc_preview: dict[str, Any] | None = None
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    oshwhub_refs: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FusionPlan:
    requirement_text: str
    registry_dir: str
    sub_requirements: list[SubRequirement]
    steps: list[SelectedModuleStep]
    power_chain: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirement_text": self.requirement_text,
            "registry_dir": self.registry_dir,
            "sub_requirements": [r.to_dict() for r in self.sub_requirements],
            "steps": [s.to_dict() for s in self.steps],
            "power_chain": self.power_chain,
            "warnings": self.warnings,
        }


def decompose_requirements(text: str) -> list[SubRequirement]:
    """Deterministically parse a Chinese/English natural-language hardware goal into structured sub-requirements."""
    reqs: list[SubRequirement] = []
    idx = 1

    # Detect global input voltage if mentioned (e.g. "24V输入" or "12V供电")
    global_vin: float | None = None
    vin_m = _VIN_RE.search(text)
    if vin_m:
        global_vin = float(vin_m.group(1))
    else:
        lead_v = re.search(r"(\d+(?:\.\d+)?)\s*V\s*(?:输入|供电|母线|总线)", text, re.IGNORECASE)
        if lead_v:
            global_vin = float(lead_v.group(1))

    # 1. Buck / DC-DC stage
    buck_vout: float | None = None
    for m in _BUCK_RE.finditer(text):
        vin = float(m.group(1)) if m.group(1) else global_vin
        vout = float(m.group(2))
        iout = float(m.group(3)) if m.group(3) else None
        buck_vout = vout
        reqs.append(
            SubRequirement(
                req_id=f"REQ{idx}",
                role=f"primary_buck_{vout:g}v",
                module_type="buck_converter",
                vin_v=vin,
                vout_v=vout,
                iout_a=iout,
                keywords=["buck", "降压", f"{vout:g}V"],
                description=f"{vin or '?'}V → {vout:g}V" + (f"/{iout:g}A" if iout else "") + " 降压电源模块",
            )
        )
        idx += 1

    # 2. LDO stage (automatically chains from Buck output if no explicit Vin specified!)
    for m in _LDO_RE.finditer(text):
        vin = float(m.group(1)) if m.group(1) else (buck_vout or (global_vin if global_vin and global_vin <= 12.0 else 5.0))
        vout = float(m.group(2))
        iout = None
        if m.group(3):
            raw_i = float(m.group(3))
            unit = (m.group(4) or "A").lower()
            iout = raw_i / 1000.0 if unit == "ma" else raw_i
        reqs.append(
            SubRequirement(
                req_id=f"REQ{idx}",
                role=f"ldo_{vout:g}v",
                module_type="ldo_regulator",
                vin_v=vin,
                vout_v=vout,
                iout_a=iout,
                keywords=["ldo", "稳压", f"{vout:g}V"],
                description=f"{vin:g}V → {vout:g}V LDO 稳压模块",
            )
        )
        idx += 1

    # 3. USB-C / Charger interface
    if re.search(r"type-?c|usb-?c|pd\s*诱骗|充电", text, re.IGNORECASE):
        reqs.append(
            SubRequirement(
                req_id=f"REQ{idx}",
                role="usb_c_interface",
                module_type="usb_c_or_charger",
                vin_v=5.0,
                keywords=["type-c", "usb-c", "供电"],
                description="Type-C 供电/通信接口模块",
            )
        )
        idx += 1

    # 4. MCU Core
    if re.search(r"mcu|主控|stm32|ch32|esp32|单片机|控制板", text, re.IGNORECASE):
        reqs.append(
            SubRequirement(
                req_id=f"REQ{idx}",
                role="mcu_core",
                module_type="mcu_core",
                vin_v=3.3,
                keywords=["mcu", "主控"],
                description="主控 MCU 核心最小系统",
            )
        )
        idx += 1

    # 5. Sensor / IMU
    if re.search(r"imu|陀螺仪|传感器|sensor|lsm6|mpu6050", text, re.IGNORECASE):
        reqs.append(
            SubRequirement(
                req_id=f"REQ{idx}",
                role="sensor_module",
                module_type="sensor_module",
                vin_v=3.3,
                keywords=["imu", "传感器"],
                description="传感器采集模块",
            )
        )
        idx += 1

    # Fallback if text only mentions generic power/regulator without structured syntax
    if not reqs:
        reqs.append(
            SubRequirement(
                req_id="REQ1",
                role="custom_module",
                module_type="ldo_regulator" if "3.3" in text else "buck_converter",
                vin_v=global_vin,
                keywords=[text.strip()[:24]],
                description=text.strip(),
            )
        )
    return reqs


def compose_fusion_plan(
    requirement_text: str,
    registry_dir: str | Path,
    online_oshwhub: bool = False,
    series: str = "E96",
) -> FusionPlan:
    """Decompose requirements, match mature open-source modules from registry, auto-chain rails, and verify safety."""
    reg_dir = Path(registry_dir).resolve()
    sub_reqs = decompose_requirements(requirement_text)
    steps: list[SelectedModuleStep] = []
    power_chain: list[str] = []
    warnings: list[str] = []

    produced_rail_by_v: dict[float, str] = {}

    for req in sub_reqs:
        matches = search_registry(
            registry_dir=reg_dir,
            module_type=req.module_type,
            min_vin_v=req.vin_v,
            target_vout_v=req.vout_v,
            min_iout_a=req.iout_a,
        )

        oshw_refs: list[dict[str, Any]] = []
        if online_oshwhub:
            kw = " ".join(req.keywords) or req.description
            oshw_res = search_oshwhub_public(kw, limit=3)
            oshw_refs = oshw_res.get("results", [])

        if not matches:
            warnings.append(
                f"[{req.req_id}] 本地开源模块仓暂无满足 `{req.description}` 的成熟模块，建议先从立创开源广场导出对应 `.eprj3` 并运行 `circuitpkg register` 入库。"
            )
            steps.append(
                SelectedModuleStep(
                    req_id=req.req_id,
                    role=req.role,
                    status="missing",
                    oshwhub_refs=oshw_refs,
                    notes=[f"未在本地仓命中满足规格的 {req.module_type} 模块"],
                )
            )
            continue

        top = matches[0]
        entry = top["entry"]
        pkg_path = _resolve_package_path(reg_dir, entry["package_path"])
        manifest = json.loads((pkg_path / "manifest.json").read_text(encoding="utf-8"))
        bounds = manifest.get("electrical_bounds") or {}

        param_overrides: dict[str, str] = {}
        if req.vin_v is not None:
            param_overrides["vin"] = f"{req.vin_v:g}V"
        if req.vout_v is not None and entry.get("tunable_vout"):
            param_overrides["vout"] = f"{req.vout_v:g}V"
        if req.iout_a is not None:
            param_overrides["iout"] = f"{req.iout_a:g}A"

        recalc_preview: dict[str, Any] | None = None
        notes: list[str] = []
        try:
            recalc = plan_parametric_recalc(manifest, param_overrides, series=series)
            recalc_preview = recalc.to_dict()
            notes.extend(recalc.warnings)
        except SafetyBoundError as exc:
            notes.append(f"安全红线警告: {exc}")

        # Auto-chain power rails cleanly between stages
        port_overrides: dict[str, str] = {}
        orig_vin_net = bounds.get("vin_net")
        orig_vout_net = bounds.get("vout_net")

        if orig_vin_net and req.vin_v is not None:
            chained_in = produced_rail_by_v.get(round(req.vin_v, 2))
            if chained_in:
                port_overrides[orig_vin_net] = chained_in
                power_chain.append(f"{chained_in} → {entry['module_id']}.{orig_vin_net}")
            else:
                target_in = f"SYS_{_v_tag(req.vin_v)}"
                port_overrides[orig_vin_net] = target_in

        if orig_vout_net and req.vout_v is not None:
            target_out = f"SYS_{_v_tag(req.vout_v)}"
            port_overrides[orig_vout_net] = target_out
            produced_rail_by_v[round(req.vout_v, 2)] = target_out
            power_chain.append(f"{entry['module_id']}.{orig_vout_net} → {target_out}")

        alts = [
            {
                "module_id": alt["entry"]["module_id"],
                "core_mpn": alt["entry"]["core_mpn"],
                "score": alt["score"],
                "reasons": alt["reasons"],
            }
            for alt in matches[1:3]
        ]

        steps.append(
            SelectedModuleStep(
                req_id=req.req_id,
                role=req.role,
                status="matched",
                module_id=entry["module_id"],
                package_path=str(pkg_path),
                core_mpn=entry["core_mpn"],
                source_project=entry["source_project"],
                score=top["score"],
                match_reasons=top["reasons"],
                param_overrides=param_overrides,
                port_overrides=port_overrides,
                recalc_preview=recalc_preview,
                alternatives=alts,
                oshwhub_refs=oshw_refs,
                notes=notes,
            )
        )

    return FusionPlan(
        requirement_text=requirement_text,
        registry_dir=str(reg_dir),
        sub_requirements=sub_reqs,
        steps=steps,
        power_chain=power_chain,
        warnings=warnings,
    )


def execute_fusion_plan(
    plan: FusionPlan,
    target_project: str | Path,
    dry_run: bool = False,
    sync_pcb: bool = True,
    verify: bool = True,
    cli_path: str | None = None,
    headless: bool = True,
    module_spacing_mil: float = 1200.0,
) -> dict[str, Any]:
    """Execute all matched steps in a `FusionPlan` sequentially into `target_project` without overlap."""
    target_ir = parse_eprj3(target_project)
    base_x, base_y = pick_safe_pcb_anchor(target_ir)

    results: list[dict[str, Any]] = []
    matched_idx = 0
    all_ok = True

    for step in plan.steps:
        if step.status != "matched" or not step.package_path:
            results.append({"req_id": step.req_id, "skipped": True, "reason": "NO_MATCHED_MODULE"})
            continue

        anchor = (round(base_x + matched_idx * module_spacing_mil, 2), base_y)
        matched_idx += 1

        res = execute_transplant(
            package_dir=step.package_path,
            target_project=target_project,
            param_overrides=step.param_overrides,
            port_overrides=step.port_overrides,
            anchor_mil=anchor,
            dry_run=dry_run,
            sync_pcb=sync_pcb,
            verify=verify,
            cli_path=cli_path,
            headless=headless,
        )
        results.append(
            {
                "req_id": step.req_id,
                "module_id": step.module_id,
                "anchor_mil": anchor,
                "ok": res.ok,
                "rolled_back": res.rolled_back,
                "error": res.error,
                "designator_map": res.plan.get("designator_map"),
                "net_map": res.plan.get("net_map"),
            }
        )
        if not res.ok:
            all_ok = False
            break

    return {
        "ok": all_ok,
        "dry_run": dry_run,
        "target_project": str(target_project),
        "executed_steps": len(results),
        "results": results,
    }


def render_fusion_plan_markdown(plan: FusionPlan) -> str:
    """Render a readable Chinese 《CircuitPkg 开源融合架构方案书》."""
    lines = [
        "# 《CircuitPkg 开源融合架构方案书》",
        "",
        f"> **用户原始需求**：{plan.requirement_text}",
        "",
        "## 一、需求拆解与成熟开源模块匹配",
        "",
        "| 需求编号 | 功能定位 | 推荐成熟模块 | 核心芯片 | 匹配得分 | 参数重算 / 端口对接 |",
        "| :---: | :--- | :--- | :--- | :---: | :--- |",
    ]
    for s in plan.steps:
        if s.status == "matched":
            params = ", ".join(f"{k}={v}" for k, v in s.param_overrides.items()) or "原参数复用"
            ports = ", ".join(f"{k}→{v}" for k, v in s.port_overrides.items()) or "默认端口"
            lines.append(
                f"| `{s.req_id}` | {s.role} | `{s.module_id}` | `{s.core_mpn}` | {s.score} | 参数: `{params}`；端口: `{ports}` |"
            )
        else:
            lines.append(f"| `{s.req_id}` | {s.role} | ⚠️ 本地仓待补充 | — | — | 请先从立创开源广场导入并 `circuitpkg register` |")

    if plan.power_chain:
        lines.extend(["", "## 二、自动串联电源树", ""])
        for edge in plan.power_chain:
            lines.append(f"- `{edge}`")

    if plan.warnings:
        lines.extend(["", "## 三、风险与补充提示", ""])
        for w in plan.warnings:
            lines.append(f"- ⚠️ {w}")

    lines.append("")
    return "\n".join(lines)


def _resolve_package_path(reg_dir: Path, raw_pkg_path: str) -> Path:
    p = Path(raw_pkg_path)
    if p.is_absolute() and p.exists():
        return p
    cand = (reg_dir.parent / p).resolve()
    if cand.exists():
        return cand
    return (reg_dir / p).resolve()


def _v_tag(v: float) -> str:
    if abs(v - round(v)) < 1e-6:
        return f"{int(round(v))}V"
    s = f"{v:g}".replace(".", "V")
    return s
