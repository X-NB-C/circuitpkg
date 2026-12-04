"""Deterministic E24/E96 parametric recalculation and electrical safety guardrail engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from circuitpkg.extractor.units import format_ohms, parse_si_value

E24_SERIES: tuple[float, ...] = (
    1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0,
    2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3,
    4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1,
)

E96_SERIES: tuple[float, ...] = (
    1.00, 1.02, 1.05, 1.07, 1.10, 1.13, 1.15, 1.18, 1.21, 1.24, 1.27, 1.30,
    1.33, 1.37, 1.40, 1.43, 1.47, 1.50, 1.54, 1.58, 1.62, 1.65, 1.69, 1.74,
    1.78, 1.82, 1.87, 1.91, 1.96, 2.00, 2.05, 2.10, 2.15, 2.21, 2.26, 2.32,
    2.37, 2.43, 2.49, 2.55, 2.61, 2.67, 2.74, 2.80, 2.87, 2.94, 3.01, 3.09,
    3.16, 3.24, 3.32, 3.40, 3.48, 3.57, 3.65, 3.74, 3.83, 3.92, 4.02, 4.12,
    4.22, 4.32, 4.42, 4.53, 4.64, 4.75, 4.87, 4.99, 5.11, 5.23, 5.36, 5.49,
    5.62, 5.76, 5.90, 6.04, 6.19, 6.34, 6.49, 6.65, 6.81, 6.98, 7.15, 7.32,
    7.50, 7.68, 7.87, 8.06, 8.25, 8.45, 8.66, 8.87, 9.09, 9.31, 9.53, 9.76,
)

STANDARD_CAP_VOLTAGES: tuple[float, ...] = (6.3, 10.0, 16.0, 25.0, 35.0, 50.0, 63.0, 100.0)


class SafetyBoundError(ValueError):
    """Raised when a requested transplant parameter violates a device's physical electrical limits."""


@dataclass(slots=True)
class DividerSolution:
    vout_target_v: float
    vref_v: float
    r_top_ohms: float
    r_bot_ohms: float
    r_top_display: str
    r_bot_display: str
    vout_actual_v: float
    error_pct: float
    divider_current_ua: float
    series: str


@dataclass(slots=True)
class RecalcPlan:
    module_id: str
    overrides: dict[str, float]
    divider: DividerSolution | None = None
    recommended_vin_cap_v: float | None = None
    recommended_vout_cap_v: float | None = None
    warnings: list[str] = field(default_factory=list)
    changes: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def generate_standard_resistors(
    series: str = "E96",
    min_ohms: float = 1e3,
    max_ohms: float = 500e3,
) -> list[float]:
    base = E96_SERIES if series.upper() == "E96" else E24_SERIES
    values: list[float] = []
    decade = 1.0
    while decade <= max_ohms:
        for b in base:
            v = round(b * decade, 4)
            if min_ohms <= v <= max_ohms:
                values.append(v)
        decade *= 10.0
    return values


def solve_feedback_divider(
    vout_target_v: float,
    vref_v: float,
    series: str = "E96",
    preferred_r_bot_ohms: float | None = None,
    min_div_current_ua: float = 10.0,
    max_div_current_ua: float = 250.0,
) -> DividerSolution:
    """Solve optimal standard E24/E96 resistor pair `(R_top, R_bot)` for `Vout = Vref * (1 + R_top / R_bot)`."""
    if vout_target_v <= vref_v:
        raise SafetyBoundError(
            f"目标输出电压 Vout={vout_target_v}V 不能小于等于芯片参考电压 Vref={vref_v}V！"
        )

    ratio_target = (vout_target_v / vref_v) - 1.0
    r_candidates = generate_standard_resistors(series=series, min_ohms=1e3, max_ohms=470e3)
    r_bot_pool = [preferred_r_bot_ohms] if preferred_r_bot_ohms else [
        r for r in generate_standard_resistors("E24", min_ohms=2e3, max_ohms=100e3)
        if min_div_current_ua <= (vref_v / r * 1e6) <= max_div_current_ua
    ]
    if not r_bot_pool:
        r_bot_pool = [10e3]

    best: DividerSolution | None = None
    for rb in r_bot_pool:
        ideal_rt = rb * ratio_target
        # Binary-like nearest candidate scan
        rt = min(r_candidates, key=lambda x: abs(x - ideal_rt))
        vout_actual = vref_v * (1.0 + rt / rb)
        err_pct = abs(vout_actual - vout_target_v) / vout_target_v * 100.0
        div_ua = vref_v / rb * 1e6
        sol = DividerSolution(
            vout_target_v=round(vout_target_v, 4),
            vref_v=vref_v,
            r_top_ohms=rt,
            r_bot_ohms=rb,
            r_top_display=format_ohms(rt),
            r_bot_display=format_ohms(rb),
            vout_actual_v=round(vout_actual, 4),
            error_pct=round(err_pct, 3),
            divider_current_ua=round(div_ua, 2),
            series=series.upper(),
        )
        if best is None or sol.error_pct < best.error_pct:
            best = sol
            if best.error_pct < 0.05:
                break

    assert best is not None
    return best


def recommend_cap_voltage(rail_v: float, derating_factor: float = 2.0) -> float:
    needed = rail_v * derating_factor
    for std_v in STANDARD_CAP_VOLTAGES:
        if std_v >= needed:
            return std_v
    return max(STANDARD_CAP_VOLTAGES[-1], round(needed, 1))


def plan_parametric_recalc(
    manifest: dict[str, Any],
    param_overrides: dict[str, str],
    series: str = "E96",
) -> RecalcPlan:
    """Validate physical bounds and compute deterministic component updates for a `.hwpm` transplant."""
    bounds = manifest.get("electrical_bounds") or {}
    module_type = str(manifest.get("module_type") or "")
    vin_max = bounds.get("vin_max_v")
    iout_max = bounds.get("iout_max_a")
    vdrop = bounds.get("vdropout_v") or 0.0

    parsed: dict[str, float] = {}
    for k, raw_v in param_overrides.items():
        val = parse_si_value(raw_v)
        if val is None:
            raise ValueError(f"无法解析参数 `{k}={raw_v}`，请使用标准工程数值（如 24V, 3.3V, 2A）。")
        parsed[k.lower()] = val

    vin = parsed.get("vin", bounds.get("vin_actual_v"))
    vout = parsed.get("vout", bounds.get("vout_actual_v"))
    iout = parsed.get("iout")

    # 1. Hard physical safety guardrails
    if vin is not None and vin_max is not None and vin > vin_max:
        raise SafetyBoundError(
            f"超芯片耐压红线：请求输入 Vin={vin}V > 核心器件上限 {vin_max}V！已拦截移植，请更换更高耐压模块。"
        )
    if iout is not None and iout_max is not None and iout > iout_max:
        raise SafetyBoundError(
            f"超输出电流红线：请求电流 Iout={iout}A > 核心器件上限 {iout_max}A！已拦截移植。"
        )
    if module_type in {"buck_converter", "ldo_regulator"} and vin is not None and vout is not None:
        if vout >= vin - vdrop:
            raise SafetyBoundError(
                f"降压/LDO 物理不可达：目标 Vout={vout}V 无法高于 Vin({vin}V) - Vdropout({vdrop}V)！"
            )

    plan = RecalcPlan(
        module_id=str(manifest.get("module_id") or "unknown"),
        overrides=parsed,
        recommended_vin_cap_v=recommend_cap_voltage(vin) if vin else None,
        recommended_vout_cap_v=recommend_cap_voltage(vout) if vout else None,
    )

    if module_type == "ldo_regulator" and vin and vout and iout:
        p_diss = (vin - vout) * iout
        if p_diss > 0.5:
            plan.warnings.append(
                f"LDO 满载热功耗达 {p_diss:.2f}W（Vin={vin}V → Vout={vout}V @ {iout}A），强烈建议改用同步 Buck 模块！"
            )

    # 2. Recalculate feedback divider if Vout overridden and module has a tunable feedback network
    if "vout" in parsed:
        tunables = manifest.get("tunable_parameters") or []
        fb_tunable = next((t for t in tunables if t.get("name") == "vout"), None)
        if fb_tunable is None:
            plan.warnings.append(
                "当前模块为固定输出型（未检测到可调 FB 分压电阻），修改 Vout 需要更换对应电压档位的芯片料号。"
            )
        else:
            sol = solve_feedback_divider(
                vout_target_v=parsed["vout"],
                vref_v=float(fb_tunable["vref_v"]),
                series=series,
            )
            plan.divider = sol
            plan.changes.append(
                {
                    "action": "update_component_value",
                    "designator": fb_tunable["r_top_designator"],
                    "old_ohms": fb_tunable["r_top_ohms"],
                    "new_ohms": sol.r_top_ohms,
                    "new_display": sol.r_top_display,
                    "reason": f"重算反馈上分压电阻以达成 Vout={sol.vout_actual_v}V（目标 {sol.vout_target_v}V，误差 {sol.error_pct}%）",
                }
            )
            plan.changes.append(
                {
                    "action": "update_component_value",
                    "designator": fb_tunable["r_bot_designator"],
                    "old_ohms": fb_tunable["r_bot_ohms"],
                    "new_ohms": sol.r_bot_ohms,
                    "new_display": sol.r_bot_display,
                    "reason": f"匹配下分压电阻（{sol.series} 标称值，分压电流 {sol.divider_current_ua}uA）",
                }
            )

    return plan
