"""Offline Replay fixture loader and HIL pass/fail evaluator for hardware-free verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from circuitpkg.hil.models import HilReport


def load_replay_fixture(fixture_path: str | Path) -> dict[str, Any]:
    p = Path(fixture_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"未找到 HIL 实测回放文件: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def evaluate_hil_against_testplan(
    testplan: dict[str, Any],
    dmm_readings: list[dict[str, Any]],
    scope_metrics: list[dict[str, Any]],
    project_name: str = "",
    mode: str = "replay",
) -> HilReport:
    """Compare real or replayed DMM/Oscilloscope measurements against a module's `hil_testplan.json`."""
    checks: list[dict[str, Any]] = []
    dmm_by_net = {str(r.get("net") or "").upper(): r for r in dmm_readings if r.get("net")}
    scope_by_net = {str(s.get("net") or "").upper(): s for s in scope_metrics if s.get("net")}

    for chk in testplan.get("dmm_checks", []):
        net = str(chk.get("net") or "")
        expected = chk.get("expected_v")
        tol_pct = float(chk.get("tolerance_pct", 5.0))
        rec = dmm_by_net.get(net.upper())
        if not rec or rec.get("value") is None:
            checks.append({"net": net, "kind": "dmm_voltage", "status": "missing", "expected_v": expected})
            continue
        actual = float(rec["value"])
        err_pct = abs(actual - expected) / expected * 100.0 if expected else 0.0
        passed = err_pct <= tol_pct
        checks.append(
            {
                "net": net,
                "kind": "dmm_voltage",
                "expected_v": expected,
                "actual_v": actual,
                "error_pct": round(err_pct, 2),
                "tolerance_pct": tol_pct,
                "status": "pass" if passed else "fail",
            }
        )

    for sc in testplan.get("scope_checks", []):
        net = str(sc.get("net") or "")
        max_mv = float(sc.get("max_allowed_mv", 50.0))
        rec = scope_by_net.get(net.upper())
        if not rec or rec.get("vpp_mv") is None:
            checks.append({"net": net, "kind": "scope_ripple", "status": "missing", "max_allowed_mv": max_mv})
            continue
        actual_mv = float(rec["vpp_mv"])
        passed = actual_mv <= max_mv
        checks.append(
            {
                "net": net,
                "kind": "scope_ripple",
                "max_allowed_mv": max_mv,
                "actual_vpp_mv": actual_mv,
                "status": "pass" if passed else "fail",
            }
        )

    overall_pass = bool(checks) and all(c["status"] == "pass" for c in checks)
    return HilReport(
        project_name=project_name,
        module_id=str(testplan.get("module_id") or ""),
        mode=mode,
        dmm_readings=dmm_readings,
        scope_metrics=scope_metrics,
        checks=checks,
        overall_pass=overall_pass,
    )
