"""CircuitPkg command-line interface."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from circuitpkg import __version__
from circuitpkg.cli_bridge.client import EasyEdaCliClient, detect_lceda_cli
from circuitpkg.composer.planner import (
    compose_fusion_plan,
    execute_fusion_plan,
    render_fusion_plan_markdown,
)
from circuitpkg.eprj3.parser import parse_eprj3
from circuitpkg.extractor.packager import build_hwpm_package
from circuitpkg.extractor.subcircuit import list_modules
from circuitpkg.registry.oshwhub import search_oshwhub_public
from circuitpkg.registry.store import (
    register_eprj3_project,
    register_hwpm_package,
    search_registry,
)
from circuitpkg.transplanter.calc import SafetyBoundError
from circuitpkg.transplanter.injector import execute_transplant
from circuitpkg.ui.server import start_ui_server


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

    reg_p = sub.add_parser("register", help="将开源 .eprj3 工程或已有 .hwpm 模块包收入本地开源模块注册表")
    reg_p.add_argument("source", type=Path, help="开源 .eprj3 工程路径或 .hwpm 目录路径")
    reg_p.add_argument("--registry", type=Path, default=Path("registry"), help="本地注册表目录（默认 ./registry）")
    reg_p.add_argument("--packages-dir", type=Path, default=Path("packages"), help=".hwpm 存放根目录（默认 ./packages）")
    reg_p.add_argument("--source-url", default=None, help="立创开源广场原链接（用于署名溯源）")
    reg_p.add_argument("--author", default=None, help="原作者名称")
    reg_p.add_argument("--license", dest="license_name", default=None, help="开源协议（如 MIT / CC-BY-SA）")
    reg_p.add_argument("--only", action="append", default=[], help="仅提取指定位号或类型（可重复）")

    src_p = sub.add_parser("search", help="按电气规格或关键词检索本地成熟开源模块仓（可选联动开源广场公开搜索）")
    src_p.add_argument("--registry", type=Path, default=Path("registry"), help="本地注册表目录（默认 ./registry）")
    src_p.add_argument("--type", dest="module_type", default=None, help="模块类型（buck_converter / ldo_regulator / usb_c_or_charger / mcu_core 等）")
    src_p.add_argument("--vin", type=float, default=None, help="最小输入耐压要求（V）")
    src_p.add_argument("--vout", type=float, default=None, help="目标输出电压（V）")
    src_p.add_argument("--iout", type=float, default=None, help="最小输出电流要求（A）")
    src_p.add_argument("--query", default=None, help="关键词搜索（芯片型号/立创C号/标签）")
    src_p.add_argument("--online", action="store_true", help="同时执行立创开源广场公开只读关键词检索")

    cmp_p = sub.add_parser("compose", help="根据自然语言功能需求检索开源模块、生成融合方案并可选一键批量剪切移植")
    cmp_p.add_argument("requirement", help="自然语言硬件功能需求（如：24V输入，需要5V/3A降压和3.3V稳压，带Type-C接口）")
    cmp_p.add_argument("--registry", type=Path, default=Path("registry"), help="本地注册表目录（默认 ./registry）")
    cmp_p.add_argument("--into", type=Path, default=None, help="目标 .eprj3 工程路径（与 --apply 或 --dry-run 配合执行移植）")
    cmp_p.add_argument("--online", action="store_true", help="附加立创开源广场公开项目参考链接")
    cmp_p.add_argument("--apply", action="store_true", help="自动调用移植引擎将匹配模块批量写入目标 .eprj3 并过门禁")
    cmp_p.add_argument("--dry-run", action="store_true", help="仅预览多模块融合方案与移植计划，不写入磁盘")
    cmp_p.add_argument("--markdown-out", type=Path, default=None, help="将《开源融合架构方案书》保存为 Markdown 文件")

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

    ui_p = sub.add_parser("ui", help="启动本地可视化 Web 上位机工作台（无需记命令，点按钮即可操作）")
    ui_p.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    ui_p.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    ui_p.add_argument("--no-browser", action="store_true", help="启动服务但不自动弹出浏览器")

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


def cmd_register(args: argparse.Namespace) -> int:
    src = args.source.resolve()
    if (src / "manifest.json").exists():
        entry = register_hwpm_package(
            package_dir=src,
            registry_dir=args.registry,
            source_url=args.source_url,
            author=args.author,
            license_name=args.license_name,
        )
        print(json.dumps({"registered": 1, "entries": [entry.to_dict()]}, ensure_ascii=False, indent=2))
        return 0

    entries = register_eprj3_project(
        eprj3_path=src,
        registry_dir=args.registry,
        packages_root=args.packages_dir,
        source_url=args.source_url,
        author=args.author,
        license_name=args.license_name,
        module_filter=args.only or None,
    )
    print(json.dumps({"registered": len(entries), "entries": [e.to_dict() for e in entries]}, ensure_ascii=False, indent=2))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    local_matches = search_registry(
        registry_dir=args.registry,
        module_type=args.module_type,
        min_vin_v=args.vin,
        target_vout_v=args.vout,
        min_iout_a=args.iout,
        query=args.query,
    )
    out: dict[str, object] = {"local_matches": local_matches}
    if args.online and (args.query or args.module_type):
        out["oshwhub_public"] = search_oshwhub_public(args.query or args.module_type, limit=5)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_compose(args: argparse.Namespace) -> int:
    plan = compose_fusion_plan(
        requirement_text=args.requirement,
        registry_dir=args.registry,
        online_oshwhub=args.online,
    )
    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(render_fusion_plan_markdown(plan), encoding="utf-8")

    output: dict[str, object] = {"fusion_plan": plan.to_dict()}
    if args.into and (args.apply or args.dry_run):
        exec_res = execute_fusion_plan(
            plan=plan,
            target_project=args.into,
            dry_run=args.dry_run or not args.apply,
            cli_path=args.cli_path,
        )
        output["execution"] = exec_res
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0 if exec_res.get("ok") else 1

    print(json.dumps(output, ensure_ascii=False, indent=2))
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
    if args.command == "register":
        return cmd_register(args)
    if args.command == "search":
        return cmd_search(args)
    if args.command == "compose":
        return cmd_compose(args)
    if args.command == "install":
        return cmd_install(args)
    if args.command == "ui":
        start_ui_server(
            host=args.host,
            port=args.port,
            cli_path=args.cli_path,
            open_browser=not args.no_browser,
        )
        return 0

    print(
        f"[CircuitPkg v{__version__}] `{args.command}` 命令骨架已就绪，将在对应开发阶段落地核心实现。",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
