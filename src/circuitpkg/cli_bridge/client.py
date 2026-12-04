"""CircuitPkg CLI bridge for EasyEDA Pro (`lceda-pro` / `easyeda-pro`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class CliDetection:
    executable: str | None
    edition: str | None
    found: bool


@dataclass(slots=True)
class CliResult:
    ok: bool
    value: Any = None
    error: dict[str, Any] | None = None
    logs: list[Any] | None = None
    duration_ms: int | None = None
    raw_stdout: str = ""
    raw_stderr: str = ""
    returncode: int = 0


def detect_lceda_cli(explicit_path: str | None = None) -> CliDetection:
    """Locate `lceda-pro` (mainland) or `easyeda-pro` (international) without launching the editor."""
    if explicit_path:
        p = Path(explicit_path)
        if p.exists():
            edition = "mainland" if "lceda" in p.name.lower() else "international"
            return CliDetection(executable=str(p), edition=edition, found=True)

    for candidate, edition in (("lceda-pro", "mainland"), ("easyeda-pro", "international")):
        resolved = shutil.which(candidate)
        if resolved:
            return CliDetection(executable=resolved, edition=edition, found=True)

    common_paths = [
        Path("D:/LCEDA/lceda-pro/lceda-pro.exe"),
        Path("C:/Program Files/LCEDA-Pro/lceda-pro.exe"),
        Path("C:/Program Files/EasyEDA-Pro/easyeda-pro.exe"),
    ]
    for p in common_paths:
        if p.exists():
            edition = "mainland" if "lceda" in p.name.lower() else "international"
            return CliDetection(executable=str(p), edition=edition, found=True)

    return CliDetection(executable=None, edition=None, found=False)


class EasyEdaCliClient:
    """Safe subprocess wrapper around the official EasyEDA Pro CLI."""

    def __init__(self, executable: str | None = None) -> None:
        detection = detect_lceda_cli(executable)
        if not detection.found or not detection.executable:
            raise FileNotFoundError(
                "未检测到嘉立创EDA专业版 CLI（lceda-pro / easyeda-pro）。"
                "请先安装 V4.1.70+ 专业版客户端或通过 --cli-path 指定可执行文件路径。"
            )
        self.executable = detection.executable
        self.edition = detection.edition

    def run(self, args: list[str], timeout_sec: float = 60.0) -> CliResult:
        """Execute a CLI subcommand and parse the uniform JSON response envelope."""
        proc = subprocess.run(
            [self.executable, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            env=os.environ.copy(),
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        parsed = _extract_json_envelope(stdout)
        if parsed is not None:
            return CliResult(
                ok=bool(parsed.get("ok", False)),
                value=parsed.get("value"),
                error=parsed.get("error"),
                logs=parsed.get("logs"),
                duration_ms=parsed.get("durationMs"),
                raw_stdout=stdout,
                raw_stderr=stderr,
                returncode=proc.returncode,
            )

        return CliResult(
            ok=proc.returncode == 0 and bool(stdout),
            value=stdout or None,
            error={"code": "NON_JSON_OUTPUT", "message": stderr or stdout} if proc.returncode != 0 else None,
            raw_stdout=stdout,
            raw_stderr=stderr,
            returncode=proc.returncode,
        )

    def doctor(self) -> CliResult:
        return self.run(["doctor"], timeout_sec=15.0)

    def mode_query(self) -> CliResult:
        return self.run(["mode", "query"], timeout_sec=15.0)

    def session_list(self) -> CliResult:
        return self.run(["session", "list"], timeout_sec=15.0)

    def format_validate(
        self,
        file_path: str | Path,
        lenient: bool = False,
        max_problems: int = 50,
    ) -> CliResult:
        """Run official `lceda-pro format validate` on an `.esch2`/`.epcb2`/`.epan2` source file."""
        norm_path = str(Path(file_path).resolve()).replace("\\", "/")
        cmd = ["format", "validate", "--file", norm_path, "--max-problems", str(max_problems)]
        if lenient:
            cmd.extend(["--lenient", "true"])
        return self.run(cmd, timeout_sec=30.0)

    def doc_format(self, search: str | None = None, type_name: str | None = None) -> CliResult:
        cmd = ["doc", "format"]
        if search:
            cmd.extend(["--search", search])
        elif type_name:
            cmd.extend(["--type", type_name])
        return self.run(cmd, timeout_sec=20.0)

    def doc_api(self, class_name: str | None = None, method_name: str | None = None) -> CliResult:
        cmd = ["doc", "api"]
        if class_name:
            cmd.extend(["--class-name", class_name])
        if method_name:
            cmd.extend(["--method-name", method_name])
        return self.run(cmd, timeout_sec=20.0)

    def open_project(self, project_path: str | Path, headless: bool = False) -> CliResult:
        norm_path = str(Path(project_path).resolve()).replace("\\", "/")
        cmd = ["open", "--path", norm_path]
        if headless:
            cmd.extend(["--headless", "true"])
        return self.run(cmd, timeout_sec=60.0)

    def close_session(self, session_id: str, destroy: bool = True) -> CliResult:
        cmd = ["session", "close", "--session", session_id]
        if destroy:
            cmd.append("--destroy")
        return self.run(cmd, timeout_sec=30.0)

    def invoke(
        self,
        session_id: str,
        code: str,
        args: dict[str, Any] | None = None,
        timeout_ms: int = 60000,
    ) -> CliResult:
        cmd = [
            "invoke",
            "--session",
            session_id,
            "--ext-uuid",
            "eda",
            "--timeout",
            str(timeout_ms),
            "--code",
            code,
        ]
        if args is not None:
            cmd.extend(["--args", json.dumps(args, ensure_ascii=False)])
        return self.run(cmd, timeout_sec=max(timeout_ms / 1000.0 + 10.0, 30.0))


def _extract_json_envelope(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        return data
                except json.JSONDecodeError:
                    continue
        return None
