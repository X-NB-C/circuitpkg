"""Deterministic circuit formula dissector and HIL testplan generator."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from circuitpkg.eprj3.models import CircuitIR, ComponentIR
from circuitpkg.extractor.subcircuit import ExtractedModule
from circuitpkg.extractor.units import format_farads, format_ohms, parse_si_value

# Known reference voltages for popular Buck / Boost / LDO regulators
_KNOWN_VREF: list[tuple[str, float]] = [
    ("TPS5430", 1.221),
    ("TPS54331", 0.8),
    ("TPS5450", 1.221),
    ("MP2315", 0.8),
    ("MP1584", 0.8),
    ("MP2359", 0.81),
    ("SY8303", 0.6),
    ("SY8205", 0.6),
    ("SY8089", 0.6),
    ("XL4015", 1.25),
    ("LM2596", 1.23),
    ("AMS1117", 1.25),
    ("MT3608", 0.6),
]


@dataclass(slots=True)
class FormulaFinding:
    category: str
    title: str
    formula: str
    components: list[str]
    computed_summary: str
    engineering_note: str
    severity: str = "info"  # info | warning | critical


@dataclass(slots=True)
class DissectionReport:
    module_id: str
    module_type: str
    core_designator: str
    core_mpn: str
    electrical_bounds: dict[str, Any] = field(default_factory=dict)
    tunable_parameters: list[dict[str, Any]] = field(default_factory=list)
    formulas: list[FormulaFinding] = field(default_factory=list)
    cost_notes: list[str] = field(default_factory=list)
    hil_testplan: dict[str, Any] = field(default_factory=dict)


def dissect_module(ir: CircuitIR, mod: ExtractedModule) -> DissectionReport:
    """Reverse-engineer deterministic electrical formulas, margins, and HIL testpoints for an extracted module."""
    core = ir.components[mod.core_designator]
    rail_voltages = {r.net_name: r.nominal_voltage for r in ir.power_rails if r.nominal_voltage is not None}
    ground_nets = {r.net_name for r in ir.power_rails if r.kind == "ground"}

    report = DissectionReport(
        module_id=mod.module_id,
        module_type=mod.module_type,
        core_designator=core.designator,
        core_mpn=core.manufacturer_part or core.value or core.designator,
    )

    # 1. Extract electrical bounds directly from embedded LCSC datasheet specs
    vin_max = parse_si_value(core.specs.get("Voltage - Supply"))
    vout_spec = parse_si_value(core.specs.get("Output Voltage"))
    iout_max = parse_si_value(core.specs.get("Output Current"))
    vdrop_spec = parse_si_value(core.specs.get("Voltage Dropout"))

    # Infer actual Vin / Vout from connected rails, pin names, and Buck output inductor
    vin_net, vout_net = _infer_vin_vout_nets(core, mod, rail_voltages, ground_nets)
    vin_actual = rail_voltages.get(vin_net) if vin_net else None
    vout_actual = rail_voltages.get(vout_net) if vout_net else vout_spec

    report.electrical_bounds = {
        "vin_net": vin_net,
        "vin_actual_v": vin_actual,
        "vin_max_v": vin_max,
        "vout_net": vout_net,
        "vout_actual_v": vout_actual,
        "iout_max_a": iout_max,
        "vdropout_v": vdrop_spec,
        "operating_temp": core.specs.get("Operating Temperature"),
    }

    # 2. Dissect Buck / Adjustable Feedback Divider
    fb_finding = _dissect_feedback_divider(core, mod, rail_voltages, ground_nets, vout_net, vout_actual)
    if fb_finding is not None:
        finding, tunable = fb_finding
        report.formulas.append(finding)
        report.tunable_parameters.append(tunable)

    # 3. Dissect LDO Dropout & Thermal Dissipation
    if mod.module_type == "ldo_regulator" and vin_actual is not None and vout_actual is not None:
        headroom = round(vin_actual - vout_actual, 3)
        i_ref = min(iout_max or 0.3, 0.3)
        p_diss = round(headroom * i_ref, 3)
        p_max_load = round(headroom * iout_max, 3) if iout_max else None
        sev = "warning" if p_diss >= 0.5 or (vdrop_spec and headroom < vdrop_spec * 1.5) else "info"
        note = (
            f"压差 ΔV = {headroom:.2f}V；按典型负载 {i_ref*1000:.0f}mA 估算功耗 P = {p_diss:.2f}W"
            + (f"（满载 {iout_max*1000:.0f}mA 时达 {p_max_load:.2f}W，SOT-23 封装建议连续功耗 < 0.4W）" if p_max_load else "")
        )
        if vdrop_spec:
            note += f"；芯片压降规格 {vdrop_spec*1000:.0f}mV，当前压差裕量充足。" if headroom >= vdrop_spec * 1.5 else f"；压差裕量偏紧（规格 {vdrop_spec*1000:.0f}mV）！"
        report.formulas.append(
            FormulaFinding(
                category="thermal_and_dropout",
                title="LDO 压差与热耗散核算",
                formula="P_diss = (Vin - Vout) × I_load",
                components=[core.designator],
                computed_summary=f"Vin={vin_actual}V, Vout={vout_actual}V, ΔV={headroom}V, P@{i_ref*1000:.0f}mA={p_diss}W",
                engineering_note=note,
                severity=sev,
            )
        )

    # 4. Dissect Decoupling Capacitors (derating + PCB proximity)
    rel_map = {item.designator: item for item in mod.pcb_relative_layout}
    for comp in mod.components:
        if not comp.designator.upper().startswith("C"):
            continue
        c_val = parse_si_value(comp.value or comp.specs.get("Capacitance"))
        v_rated = parse_si_value(comp.specs.get("Voltage Rated"))
        cap_rails = [n for n in comp.nets.values() if n in rail_voltages and n not in ground_nets]
        if not cap_rails:
            continue
        rail = cap_rails[0]
        v_rail = rail_voltages[rail]
        rel = rel_map.get(comp.designator)
        dist_str = f"，PCB 距核心芯片 {rel.distance_mm:.2f}mm" if rel else ""
        sev = "info"
        notes: list[str] = []
        if v_rated and v_rail > 0:
            ratio = v_rated / v_rail
            notes.append(f"耐压降额比 = {v_rated:.1f}V / {v_rail:.1f}V = {ratio:.2f}x")
            if ratio < 1.5:
                sev = "warning"
                notes.append("MLCC 直流偏压（DC-Bias）会大幅衰减容值，建议耐压 ≥ 2× 轨压")
        if rel and rel.distance_mm > 8.0:
            sev = "warning"
            notes.append(f"去耦电容距 IC 偏远（{rel.distance_mm:.1f}mm > 8mm），可能增大高频回路电感")

        report.formulas.append(
            FormulaFinding(
                category="decoupling_and_derating",
                title=f"滤波/去耦电容 {comp.designator}（{rail}）",
                formula="V_rated ≥ 2 × V_rail (MLCC DC-Bias 裕量)",
                components=[comp.designator],
                computed_summary=f"{format_farads(c_val) if c_val else (comp.value or '?')} @ {rail} ({v_rail}V){dist_str}",
                engineering_note="；".join(notes) if notes else f"为 {rail} 电源轨提供高频/储能去耦{dist_str}。",
                severity=sev,
            )
        )

    # 5. Dissect USB-C CC 5.1k pull-down & I2C pull-up resistors
    for comp in mod.components:
        if not comp.designator.upper().startswith("R"):
            continue
        r_val = parse_si_value(comp.value or comp.specs.get("Resistance"))
        r_nets = list(comp.nets.values())
        if any("CC1" in n.upper() or "CC2" in n.upper() for n in r_nets) and any(n in ground_nets for n in r_nets):
            ok = r_val is not None and 4800 <= r_val <= 5400
            report.formulas.append(
                FormulaFinding(
                    category="usbc_cc",
                    title=f"USB-C CC 下拉识别电阻 {comp.designator}",
                    formula="R_d = 5.1kΩ (±1%) → 声明 UFP 5V Sink",
                    components=[comp.designator],
                    computed_summary=f"{format_ohms(r_val) if r_val else (comp.value or '?')} ({'符合规范' if ok else '偏离 5.1kΩ 规范！'})",
                    engineering_note="USB-C C-to-C 供电必须对 CC1/CC2 分别接独立 5.1kΩ 下拉至 GND，否则不支持 C-to-C 线取电。",
                    severity="info" if ok else "critical",
                )
            )

    # 6. BOM Basic vs Extended Part Cost Audit
    ext_parts = [
        f"{c.designator} ({c.manufacturer_part or c.value or '?'} / {c.lcsc_part or '无C号'})"
        for c in mod.components
        if c.jlcpcb_part_class and "extended" in c.jlcpcb_part_class.lower()
    ]
    if ext_parts:
        report.cost_notes.append(
            f"模块内包含 {len(ext_parts)} 颗立创扩展库物料（可能产生 SMT 换料费）：{', '.join(ext_parts[:8])}"
        )
    else:
        report.cost_notes.append("模块内物料均为立创基础库或未标记扩展库，SMT 贴片成本友好。")

    # 7. Auto-generate HIL verification testplan for UT61E+ & Tektronix SCPI
    report.hil_testplan = _build_hil_testplan(mod, vin_net, vin_actual, vout_net, vout_actual, ground_nets)
    return report


def _infer_vin_vout_nets(
    core: ComponentIR,
    mod: ExtractedModule,
    rail_voltages: dict[str, float],
    ground_nets: set[str],
) -> tuple[str | None, str | None]:
    vin_net = None
    vout_net = None

    # Prefer explicit pin names from SYMBOL
    for pin_num, net_name in core.nets.items():
        if net_name in ground_nets:
            continue
        pname = (core.pin_names.get(pin_num) or "").upper()
        if any(k in pname for k in ("VIN", "IN", "VDD", "VCC", "VBUS")) and "OUT" not in pname:
            if vin_net is None or (rail_voltages.get(net_name, 0) > rail_voltages.get(vin_net, 0)):
                vin_net = net_name
        elif any(k in pname for k in ("VOUT", "OUT", "VO")):
            vout_net = net_name

    # For Buck/Boost converters, regulated VOUT sits on the far side of power inductor L* (not directly on IC pins)
    if vout_net is None:
        for comp in mod.components:
            if comp.designator.upper().startswith("L"):
                for n in comp.nets.values():
                    if n != vin_net and n not in ground_nets and n in rail_voltages:
                        vout_net = n
                        break
            if vout_net is not None:
                break

    # Fallback: pick highest voltage power rail in module as Vin and lower power rail as Vout
    module_rails = sorted(
        [(rail_voltages[n], n) for n in set(mod.external_ports) if n in rail_voltages and n not in ground_nets],
        reverse=True,
    )
    if vin_net is None and module_rails:
        vin_net = module_rails[0][1]
    if vout_net is None and len(module_rails) >= 2:
        for _v, n in reversed(module_rails):
            if n != vin_net:
                vout_net = n
                break
    return vin_net, vout_net


def _dissect_feedback_divider(
    core: ComponentIR,
    mod: ExtractedModule,
    rail_voltages: dict[str, float],
    ground_nets: set[str],
    vout_net: str | None,
    vout_actual: float | None,
) -> tuple[FormulaFinding, dict[str, Any]] | None:
    # Find FB / ADJ / VFB net on core
    fb_net = None
    for pin_num, net_name in core.nets.items():
        pname = (core.pin_names.get(pin_num) or "").upper()
        if pname in {"FB", "VFB", "ADJ", "VSENSE"} or "FB" in net_name.upper():
            fb_net = net_name
            break
    if not fb_net:
        return None

    r_top: ComponentIR | None = None
    r_bot: ComponentIR | None = None
    for comp in mod.components:
        if not comp.designator.upper().startswith("R"):
            continue
        r_nets = set(comp.nets.values())
        if fb_net not in r_nets:
            continue
        other_nets = r_nets - {fb_net}
        if other_nets & ground_nets:
            r_bot = comp
        elif vout_net and vout_net in other_nets:
            r_top = comp
        elif any(n in rail_voltages for n in other_nets):
            r_top = comp

    if not (r_top and r_bot):
        return None

    rt_val = parse_si_value(r_top.value or r_top.specs.get("Resistance"))
    rb_val = parse_si_value(r_bot.value or r_bot.specs.get("Resistance"))
    if not (rt_val and rb_val and rb_val > 0):
        return None

    vref = _lookup_vref(core, rt_val, rb_val, vout_actual)
    vout_calc = round(vref * (1.0 + rt_val / rb_val), 3)
    err_pct = round(abs(vout_calc - vout_actual) / vout_actual * 100.0, 2) if vout_actual else None

    summary = f"R_top({r_top.designator})={format_ohms(rt_val)}, R_bot({r_bot.designator})={format_ohms(rb_val)}, Vref={vref}V → Vout≈{vout_calc}V"
    if err_pct is not None:
        summary += f"（与轨名 {vout_actual}V 偏差 {err_pct}%）"

    finding = FormulaFinding(
        category="feedback_divider",
        title="开关电源 / 可调稳压反馈分压网络",
        formula="Vout = Vref × (1 + R_top / R_bot)",
        components=[core.designator, r_top.designator, r_bot.designator],
        computed_summary=summary,
        engineering_note="修改目标输出电压时，可固定或优选 E96 1% 精密电阻重算 R_top / R_bot，同时校验输出电容耐压裕量。",
        severity="warning" if (err_pct is not None and err_pct > 5.0) else "info",
    )
    tunable = {
        "name": "vout",
        "formula": "Vout = Vref * (1 + R_top / R_bot)",
        "vref_v": vref,
        "r_top_designator": r_top.designator,
        "r_top_ohms": rt_val,
        "r_bot_designator": r_bot.designator,
        "r_bot_ohms": rb_val,
        "current_vout_v": vout_calc,
    }
    return finding, tunable


def _lookup_vref(core: ComponentIR, rt: float, rb: float, vout_actual: float | None) -> float:
    mpn = (core.manufacturer_part or "").upper()
    for prefix, vref in _KNOWN_VREF:
        if prefix in mpn:
            return vref
    if vout_actual and (1.0 + rt / rb) > 0:
        inferred = vout_actual / (1.0 + rt / rb)
        # Snap to nearest common datasheet Vref
        common = [0.6, 0.765, 0.8, 0.81, 0.925, 1.0, 1.2, 1.221, 1.23, 1.25]
        return min(common, key=lambda v: abs(v - inferred))
    return 0.8


def _build_hil_testplan(
    mod: ExtractedModule,
    vin_net: str | None,
    vin_actual: float | None,
    vout_net: str | None,
    vout_actual: float | None,
    ground_nets: set[str],
) -> dict[str, Any]:
    gnd = sorted(ground_nets)[0] if ground_nets else "GND"
    dmm_checks: list[dict[str, Any]] = []
    scope_checks: list[dict[str, Any]] = []

    if vin_net:
        dmm_checks.append(
            {
                "instrument": "ut61eplus",
                "mode": "DCV",
                "net": vin_net,
                "reference": gnd,
                "expected_v": vin_actual,
                "tolerance_pct": 5.0,
                "pre_power_resistance_min_ohms": 20.0,
            }
        )
    if vout_net:
        dmm_checks.append(
            {
                "instrument": "ut61eplus",
                "mode": "DCV",
                "net": vout_net,
                "reference": gnd,
                "expected_v": vout_actual,
                "tolerance_pct": 3.0,
                "pre_power_resistance_min_ohms": 20.0,
            }
        )
        scope_checks.append(
            {
                "instrument": "scpi_scope",
                "coupling": "AC",
                "net": vout_net,
                "reference": gnd,
                "metric": "ripple_vpp_mv",
                "max_allowed_mv": 50.0 if mod.module_type == "buck_converter" else 20.0,
                "bandwidth_limit_mhz": 20,
            }
        )

    return {
        "module_id": mod.module_id,
        "core_designator": mod.core_designator,
        "stage1_cold_check": f"上电前先用 UT61E+ 电阻/蜂鸣档测量 {vin_net or 'VIN'} 与 {vout_net or 'VOUT'} 对 {gnd} 阻值，确认无对地短路（>20Ω）。",
        "dmm_checks": dmm_checks,
        "scope_checks": scope_checks,
    }


def render_formula_card_markdown(mod: ExtractedModule, report: DissectionReport) -> str:
    """Render the human-readable Chinese 《大神设计公式拆解卡》 Markdown file."""
    lines = [
        f"# 《大神设计公式拆解卡》— `{mod.module_id}`",
        "",
        f"> **来源工程**：`{mod.source_project}` ｜ **核心器件**：`{report.core_designator}`（`{report.core_mpn}`） ｜ **模块类型**：`{mod.module_type}`",
        "",
        "## 一、电气边界与对外端口",
        "",
        f"- **输入电源轨**：`{report.electrical_bounds.get('vin_net') or '未知'}`（当前 `{report.electrical_bounds.get('vin_actual_v')}` V，器件耐压上限 `{report.electrical_bounds.get('vin_max_v')}` V）",
        f"- **输出电源轨**：`{report.electrical_bounds.get('vout_net') or '未知'}`（目标 `{report.electrical_bounds.get('vout_actual_v')}` V，最大输出电流 `{report.electrical_bounds.get('iout_max_a')}` A）",
        f"- **对外接口网络**：`{', '.join(mod.external_ports) if mod.external_ports else '无'}`",
        f"- **内部连接网络**：`{', '.join(mod.internal_nets) if mod.internal_nets else '无'}`",
        "",
        "## 二、关键电路公式与裕量反推",
        "",
    ]

    if not report.formulas:
        lines.append("- 本模块暂无自动识别的阻容公式，可结合芯片数据手册与 AI 语义层进一步拆解。")
    else:
        for idx, f in enumerate(report.formulas, start=1):
            badge = {"critical": "🔴 CRITICAL", "warning": "🟡 WARNING", "info": "🟢 INFO"}.get(f.severity, "ℹ️")
            lines.extend(
                [
                    f"### {idx}. {f.title}（{badge}）",
                    f"- **物理公式**：`{f.formula}`",
                    f"- **涉及器件**：`{', '.join(f.components)}`",
                    f"- **核算结果**：{f.computed_summary}",
                    f"- **工程解读**：{f.engineering_note}",
                    "",
                ]
            )

    lines.extend(["## 三、PCB 黄金相对布局摘要（以核心 IC 为原点）", ""])
    if not mod.pcb_relative_layout:
        lines.append("- 源工程暂无 PCB 坐标信息（纯原理图工程）。")
    else:
        lines.append("| 位号 | 角色 | ΔX (mm) | ΔY (mm) | 距核心距离 (mm) | 旋转角 | 图层 |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | :---: |")
        for item in mod.pcb_relative_layout:
            lines.append(
                f"| `{item.designator}` | {item.role} | {item.dx_mm:+.2f} | {item.dy_mm:+.2f} | {item.distance_mm:.2f} | {item.angle:.0f}° | L{item.layer_id} |"
            )

    lines.extend(["", "## 四、立创 SMT 成本提示", ""])
    for note in report.cost_notes:
        lines.append(f"- {note}")

    lines.extend(["", "## 五、建议实验台实测点（UT61E+ & Tektronix SCPI）", ""])
    lines.append(f"- **冷测防短路**：{report.hil_testplan.get('stage1_cold_check')}")
    for chk in report.hil_testplan.get("dmm_checks", []):
        lines.append(
            f"- **UT61E+ 直流电压**：测 `{chk['net']}` 对 `{chk['reference']}`，目标 `{chk['expected_v']}V ± {chk['tolerance_pct']}%`"
        )
    for sc in report.hil_testplan.get("scope_checks", []):
        lines.append(
            f"- **泰克示波器（AC 耦合 / 20MHz 带宽限制）**：测 `{sc['net']}` 开关纹波，目标 `Vpp ≤ {sc['max_allowed_mv']} mV`"
        )
    lines.append("")
    return "\n".join(lines)
