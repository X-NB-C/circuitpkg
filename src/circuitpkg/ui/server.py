"""Zero-dependency local HTTP workbench server exposing CircuitPkg capabilities to the browser UI."""

from __future__ import annotations

import json
import threading
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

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
from circuitpkg.hil.scpi_scope import capture_tektronix_metrics, list_scpi_scopes
from circuitpkg.hil.ut61eplus import Ut61ePlusDevice, probe_ut61e_status
from circuitpkg.registry.store import load_registry, register_hwpm_package
from circuitpkg.transplanter.calc import SafetyBoundError
from circuitpkg.transplanter.injector import execute_transplant

STATIC_DIR = Path(__file__).parent / "static"


def _repo_root() -> Path:
    # Works both in editable source tree and installed mode (defaults to cwd if registry exists)
    cwd = Path.cwd()
    if (cwd / "registry").exists() or (cwd / "packages").exists():
        return cwd
    src_root = Path(__file__).resolve().parents[3]
    return src_root if src_root.exists() else cwd


class CircuitPkgApi:
    """Testable service facade backing the local Web workbench."""

    def __init__(self, workspace_root: str | Path | None = None, cli_path: str | None = None) -> None:
        self.root = Path(workspace_root).resolve() if workspace_root else _repo_root()
        self.registry_dir = self.root / "registry"
        self.packages_dir = self.root / "packages"
        self.cli_path = cli_path
        self._dmm: Ut61ePlusDevice | None = None
        self._dmm_lock = threading.Lock()

    def browse_eprj3_dialog(self) -> dict[str, Any]:
        """Open a native OS file picker dialog for selecting a `.eprj3` project file."""
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            chosen = filedialog.askopenfilename(
                title="选择嘉立创EDA 专业版 .eprj3 工程文件",
                filetypes=[("嘉立创EDA 工程 (*.eprj3)", "*.eprj3"), ("所有文件", "*.*")],
            )
            root.destroy()
            return {"ok": True, "path": chosen or ""}
        except Exception as exc:
            return {"ok": False, "path": "", "error": str(exc)}

    def hil_status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "ut61eplus": probe_ut61e_status(),
            "scpi_scopes": list_scpi_scopes(),
        }

    def hil_read_ut61e(self) -> dict[str, Any]:
        with self._dmm_lock:
            if self._dmm is None:
                self._dmm = Ut61ePlusDevice()
            reading = self._dmm.poll_once(timeout_sec=2.0)
            if reading is None:
                # Reset handle once in case the meter was replugged
                self._dmm.close()
                self._dmm = Ut61ePlusDevice()
                reading = self._dmm.poll_once(timeout_sec=2.0)
            if reading is None:
                return {
                    "ok": False,
                    "connected": False,
                    "error": "未收到 UT61E+ 数据帧。请确认：1) 万用表已开机并接好 USB 线；2) 已关闭官方或其它占用万用表的上位机软件。",
                }
            return {"ok": True, "connected": True, "reading": reading.to_dict()}

    def hil_capture_scope(self, resource_name: str, channel: str = "CH1") -> dict[str, Any]:
        metrics = capture_tektronix_metrics(resource_name, channel=channel)
        return {"ok": True, "metrics": metrics.to_dict()}

    def hil_save_capture(self, filename: str, payload: dict[str, Any]) -> dict[str, Any]:
        safe_name = "".join(ch if ch.isalnum() or ch in ("_", "-", ".") else "_" for ch in filename)
        if not safe_name.endswith(".json"):
            safe_name += ".json"
        out_dir = self.root / "tmp" / "hil_captures"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / safe_name
        out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "saved_path": str(out_file)}

    def doctor(self) -> dict[str, Any]:
        det = detect_lceda_cli(self.cli_path)
        out: dict[str, Any] = {
            "version": __version__,
            "workspace": str(self.root),
            "cli_detected": det.found,
            "cli_executable": det.executable,
            "cli_edition": det.edition,
            "connected": False,
            "bridge_version": None,
            "mode": None,
        }
        if det.found and det.executable:
            client = EasyEdaCliClient(det.executable)
            d = client.doctor()
            m = client.mode_query()
            if d.ok and isinstance(d.value, dict):
                out["connected"] = bool(d.value.get("connected"))
                out["bridge_version"] = d.value.get("bridgeVersion")
            if m.ok and isinstance(m.value, dict):
                out["mode"] = m.value.get("mode")
        return out

    def inspect_project(self, project_path: str) -> dict[str, Any]:
        ir = parse_eprj3(project_path)
        return {"ok": True, "summary": ir.summary()}

    def list_project_modules(self, project_path: str) -> dict[str, Any]:
        ir = parse_eprj3(project_path)
        cands = [asdict(c) for c in list_modules(ir)]
        return {"ok": True, "project_name": ir.project_name, "modules": cands}

    def extract_and_register(
        self,
        project_path: str,
        module_query: str,
        source_url: str | None = None,
        author: str | None = None,
        license_name: str | None = "MIT",
    ) -> dict[str, Any]:
        ir = parse_eprj3(project_path)
        cands = list_modules(ir)
        # Build clean output folder name
        safe_q = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in module_query.lower())
        out_dir = self.packages_dir / f"pkg_{safe_q}"
        ext = build_hwpm_package(ir, module_query, out_dir)
        entry = register_hwpm_package(
            package_dir=out_dir,
            registry_dir=self.registry_dir,
            source_url=source_url or None,
            author=author or None,
            license_name=license_name or None,
        )
        formula_md = (Path(ext["out_dir"]) / "formula_card.md").read_text(encoding="utf-8")
        hil_plan = json.loads((Path(ext["out_dir"]) / "hil_testplan.json").read_text(encoding="utf-8"))
        return {
            "ok": True,
            "extracted": ext,
            "entry": entry.to_dict(),
            "formula_card_md": formula_md,
            "hil_testplan": hil_plan,
            "total_candidates": len(cands),
        }

    def get_registry(self) -> dict[str, Any]:
        entries = load_registry(self.registry_dir)
        items: list[dict[str, Any]] = []
        for e in entries:
            d = e.to_dict()
            pkg_path = (self.root / e.package_path).resolve() if not Path(e.package_path).is_absolute() else Path(e.package_path)
            card_file = pkg_path / "formula_card.md"
            hil_file = pkg_path / "hil_testplan.json"
            d["formula_card_md"] = card_file.read_text(encoding="utf-8") if card_file.exists() else ""
            d["hil_testplan"] = json.loads(hil_file.read_text(encoding="utf-8")) if hil_file.exists() else {}
            d["abs_package_path"] = str(pkg_path)
            items.append(d)
        return {"ok": True, "total": len(items), "modules": items}

    def compose(
        self,
        requirement: str,
        online_oshwhub: bool = False,
        target_project: str | None = None,
        apply: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        plan = compose_fusion_plan(
            requirement_text=requirement,
            registry_dir=self.registry_dir,
            online_oshwhub=online_oshwhub,
        )
        md = render_fusion_plan_markdown(plan)
        resp: dict[str, Any] = {
            "ok": True,
            "fusion_plan": plan.to_dict(),
            "plan_markdown": md,
        }
        if target_project:
            exec_res = execute_fusion_plan(
                plan=plan,
                target_project=target_project,
                dry_run=(not apply) or dry_run,
                cli_path=self.cli_path,
                headless=True,
            )
            resp["execution"] = exec_res
            resp["ok"] = bool(exec_res.get("ok"))
        return resp

    def install(
        self,
        package_path: str,
        target_project: str,
        param_overrides: dict[str, str] | None = None,
        port_overrides: dict[str, str] | None = None,
        dry_run: bool = True,
        sync_pcb: bool = True,
        headless: bool = True,
    ) -> dict[str, Any]:
        try:
            res = execute_transplant(
                package_dir=package_path,
                target_project=target_project,
                param_overrides=param_overrides or {},
                port_overrides=port_overrides or {},
                dry_run=dry_run,
                sync_pcb=sync_pcb,
                verify=not dry_run,
                cli_path=self.cli_path,
                headless=headless,
            )
            return res.to_dict()
        except SafetyBoundError as exc:
            return {"ok": False, "blocked_by_safety_guard": True, "error": str(exc)}


def make_handler(api: CircuitPkgApi) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Keep terminal clean

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            try:
                if self.path in ("/", "/index.html"):
                    html = (STATIC_DIR / "index.html").read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return
                if self.path == "/api/doctor":
                    self._send_json(api.doctor())
                    return
                if self.path == "/api/registry":
                    self._send_json(api.get_registry())
                    return
                if self.path == "/api/hil/status":
                    self._send_json(api.hil_status())
                    return
                if self.path == "/api/hil/ut61e/read":
                    self._send_json(api.hil_read_ut61e())
                    return
                if self.path == "/api/browse/eprj3":
                    self._send_json(api.browse_eprj3_dialog())
                    return
                self._send_json({"ok": False, "error": f"Not found: {self.path}"}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self) -> None:  # noqa: N802
            try:
                body = self._read_json()
                if self.path == "/api/inspect":
                    self._send_json(api.inspect_project(str(body.get("project_path") or "")))
                    return
                if self.path == "/api/extract/list":
                    self._send_json(api.list_project_modules(str(body.get("project_path") or "")))
                    return
                if self.path == "/api/extract/run":
                    self._send_json(
                        api.extract_and_register(
                            project_path=str(body.get("project_path") or ""),
                            module_query=str(body.get("module") or ""),
                            source_url=body.get("source_url"),
                            author=body.get("author"),
                            license_name=body.get("license_name") or "MIT",
                        )
                    )
                    return
                if self.path == "/api/compose":
                    self._send_json(
                        api.compose(
                            requirement=str(body.get("requirement") or ""),
                            online_oshwhub=bool(body.get("online_oshwhub", False)),
                            target_project=body.get("target_project") or None,
                            apply=bool(body.get("apply", False)),
                            dry_run=bool(body.get("dry_run", True)),
                        )
                    )
                    return
                if self.path == "/api/install":
                    self._send_json(
                        api.install(
                            package_path=str(body.get("package_path") or ""),
                            target_project=str(body.get("target_project") or ""),
                            param_overrides=body.get("param_overrides") or {},
                            port_overrides=body.get("port_overrides") or {},
                            dry_run=bool(body.get("dry_run", True)),
                            sync_pcb=bool(body.get("sync_pcb", True)),
                            headless=bool(body.get("headless", True)),
                        )
                    )
                    return
                if self.path == "/api/hil/scope/capture":
                    self._send_json(
                        api.hil_capture_scope(
                            resource_name=str(body.get("resource") or ""),
                            channel=str(body.get("channel") or "CH1"),
                        )
                    )
                    return
                if self.path == "/api/hil/save":
                    self._send_json(
                        api.hil_save_capture(
                            filename=str(body.get("filename") or "hil_capture.json"),
                            payload=body.get("payload") or {},
                        )
                    )
                    return
                self._send_json({"ok": False, "error": f"Not found: {self.path}"}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.BAD_REQUEST)

    return Handler


def start_ui_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    workspace_root: str | Path | None = None,
    cli_path: str | None = None,
    open_browser: bool = True,
) -> None:
    """Run the CircuitPkg local Web workbench until Ctrl+C."""
    api = CircuitPkgApi(workspace_root=workspace_root, cli_path=cli_path)
    server = ThreadingHTTPServer((host, port), make_handler(api))
    url = f"http://{host}:{port}"
    print(f"[CircuitPkg 上位机工作台] 已启动: {url}")
    print("按 Ctrl+C 停止服务。")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[CircuitPkg] 服务已停止。")
    finally:
        server.server_close()
