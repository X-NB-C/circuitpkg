"""CircuitPkg command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from circuitpkg import __version__
from circuitpkg.cli_bridge.client import EasyEdaCliClient, detect_lceda_cli
from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.extractor.packager import build_hwpm_package
from circuitpkg.extractor.subcircuit import list_modules
from circuitpkg.transplanter.calc import SafetyBoundError
from circuitpkg.transplanter.injector import execute_transplant


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="circuitpkg",
        description="CircuitPkg（芯积木）— 嘉立创EDA 开源模块参数化移植与真实仪表在环（HIL）优化 AI Agent",
    )
    parser.add_argument("--version", action="version", version=f"circuitpkg {__version__}")
    parser.add_argument("--cli-path", default=None, help="手动指定 lceda-pro / easyeda-pro 路径")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="探测本机嘉立创EDA CLI 安装状态、运行模式与桥接连通性")

    insp_p = sub.add_parser("inspect", help="解析 .eprj3 工程并输出器件、立创料号、网表与电源树摘要")
    insp_p.add_argument("project", type=Path, help=".eprj3 文件或工程目录路径")
    insp_p.add_argument("--validate", action="store_true", help="同时调用 lceda-pro format validate 校验源码完整性")

    ext_p = sub.add_parser("extract", help="从开源 .eprj3 中挖掘子模块并反推设计公式（生成 .hwpm）")
    ext_p.add_argument("project", type=Path, help="源开源 .eprj3 路径")
    ext_p.add_argument("--list", action="store_true", help="列出该工程中所有可提取的功能子模块候选")
    ext_p.add_argument("--module", default=None, help="目标提取子模块位号或关键字（如 U4 / buck / ldo）")
    ext_p.add_argument("--out", type=Path, default=None, help="输出 .hwpm 模块包目录")

    ins_p = sub.add_parser("install", help="按新电气规格重算阻容并无损移植 .hwpm 到目标 .eprj3")
    ins_p.add_argument("package", type=Path, help=".hwpm 模块包路径")
    ins_p.add_argument("--into", type=Path, required=True, help="目标 .eprj3 工程路径")
    ins_p.add_argument("--param", action="append", default=[], help="覆盖电气参数（如 --param vin=24V --param vout=3.3V）")
    ins_p.add_argument("--port", action="append", default=[], help="重映射对外端口网络（如 --port 5V=VIN_5V --port 3V3=AUX_3V3）")
    ins_p.add_argument("--series", choices=["E24", "E96"], default="E96", help="标准阻值系列（默认 E96 1%）")
    ins_p.add_argument("--anchor-x", type=float, default=None, help="PCB 移植落位锚点 X 坐标（mil）")
    ins_p.add_argument("--anchor-y", type=float, default=None, help="PCB 移植落位锚点 Y 坐标（mil）")
    ins_p.add_argument("--no-pcb", action="store_true", help="仅写入原理图，跳过 PCB 同步与相对落位")
    ins_p.add_argument("--headless", action="store_true", help="以隐藏窗口模式运行 lceda-pro 会话")
    ins_p.add_argument("--dry-run", action="store_true", help="仅预览重算结果、位号/网络重映射与 PCB 坐标，不写入磁盘")
    ins_p.add_argument("--verify", action="store_true", help="写入后执行 format validate 与 ERC/DRC 门禁（失败自动回滚）")

    ver_p = sub.add_parser("verify", help="通过真机仪表（UT61E+ / Tektronix SCPI）或 Replay 录制包采集实测数据")
    ver_p.add_argument("project", type=Path, help="待验证 .eprj3 路径")
    ver_p.add_argument("--hil", choices=["ut61eplus", "scpi", "both", "replay"], default="replay", help="仪表采集后端")
    ver_p.add_argument("--fixture", type=Path, default=None, help="Replay 模式下的真实录制数据包 JSON")

    opt_p = sub.add_parser("optimize", help="结合 HIL 实测数据反推故障高亮或自动改版优化 .eprj3")
    opt_p.add_argument("project", type=Path, help="目标 .eprj3 路径")
    opt_p.add_argument("--hil-report", type=Path, required=True, help="verify 生成的实测报告 JSON")
    opt_p.add_argument("--auto-verify", action="store_true", help="改版后自动重跑 ERC/DRC 并在新增违例时回滚")

    bench_p = sub.add_parser("bench", help="在同一测试集上横向验证 10+ 家大模型厂商兼容性")
    bench_p.add_argument("--providers", default="all", help="逗号分隔的厂商列表，或 all")

    return parser


def _parse_kv_list(items: list[str], flag_name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for kv in items:
        if "=" not in kv:
            raise ValueError(f"无效 `{flag_name}` 格式 `{kv}`，应为 `key=value`。")
        k, v = kv.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def cmd_doctor(cli_path: str | None) -> int:
    detection = detect_lceda_cli(cli_path)
    report: dict[str, object] = {
        "circuitpkg_version": __version__,
        "cli_detected": detection.found,
        "cli_executable": detection.executable,
        "cli_edition": detection.edition,
    }
    if not detection.found:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    client = EasyEdaCliClient(detection.executable)
    res = client.doctor()
    mode_res = client.mode_query()
    report["doctor_ok"] = res.ok
    report["doctor_value"] = res.value
    report["mode"] = mode_res.value if mode_res.ok else None
    if res.error:
        report["doctor_error"] = res.error
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if res.ok else 2


def cmd_inspect(project: Path, validate: bool, cli_path: str | None) -> int:
    ir = parse_eprj3(project)
    out = ir.summary()
    if validate:
        client = EasyEdaCliClient(cli_path)
        validations: dict[str, object] = {}
        for f in [*ir.schematic_files, *ir.pcb_files]:
            vres = client.format_validate(f, lenient=True)
            validations[Path(f).name] = {
                "ok": vres.ok,
                "error": vres.error,
                "summary": (vres.value.get("summary") if isinstance(vres.value, dict) else vres.value),
            }
        out["format_validation"] = validations
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_extract(project: Path, list_only: bool, module: str | None, out_dir: Path | None) -> int:
    ir = parse_eprj3(project)
    if list_only or not module:
        cands = [asdict(c) for c in list_modules(ir)]
        print(json.dumps({"project": ir.project_name, "modules": cands}, ensure_ascii=False, indent=2))
        return 0
    if not out_dir:
        print("错误：提取模块时请通过 `--out <目录>` 指定输出 `.hwpm` 目录。", file=sys.stderr)
        return 2
    result = build_hwpm_package(ir, module, out_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    try:
        param_overrides = _parse_kv_list(args.param, "--param")
        port_overrides = _parse_kv_list(args.port, "--port")
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    anchor = (
        (args.anchor_x, args.anchor_y)
        if args.anchor_x is not None and args.anchor_y is not None
        else None
    )

    try:
        result = execute_transplant(
            package_dir=args.package,
            target_project=args.into,
            param_overrides=param_overrides,
            port_overrides=port_overrides,
            series=args.series,
            anchor_mil=anchor,
            dry_run=args.dry_run,
            sync_pcb=not args.no_pcb,
            verify=args.verify or not args.dry_run,
            cli_path=args.cli_path,
            headless=args.headless,
        )
    except SafetyBoundError as exc:
        print(json.dumps({"ok": False, "blocked_by_safety_guard": True, "reason": str(exc)}, ensure_ascii=False, indent=2))
        return 3

    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        return cmd_doctor(args.cli_path)
    if args.command == "inspect":
        return cmd_inspect(args.project, args.validate, args.cli_path)
    if args.command == "extract":
        return cmd_extract(args.project, args.list, args.module, args.out)
    if args.command == "install":
        return cmd_install(args)

    print(
        f"[CircuitPkg v{__version__}] `{args.command}` 命令骨架已就绪，将在对应开发阶段落地核心实现。",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
