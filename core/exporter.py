"""Export compiled Python scripts and optionally bundle standalone Windows .exe via PyInstaller."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from core.compiler import compile_graph_to_python

BASE_DIR = Path(__file__).resolve().parent.parent
EXPORTS_DIR = BASE_DIR / "exports"


def _safe_stem(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\s]+', "_", (name or "flow_script").strip()).strip("_")
    return cleaned or "flow_script"


def export_python_script(graph: dict[str, Any]) -> dict[str, Any]:
    compiled = compile_graph_to_python(graph)
    if not compiled["ok"]:
        return {"ok": False, "error": "; ".join(compiled.get("warnings", ["编译失败"]))}

    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(graph.get("name", "flow_script"))
    out_file = EXPORTS_DIR / f"{stem}.py"
    out_file.write_text(compiled["code"], encoding="utf-8")
    return {
        "ok": True,
        "path": str(out_file),
        "filename": out_file.name,
        "warnings": compiled.get("warnings", []),
    }


def build_standalone_exe(graph: dict[str, Any]) -> dict[str, Any]:
    exp = export_python_script(graph)
    if not exp["ok"]:
        return exp

    py_path = Path(exp["path"])
    stem = py_path.stem
    build_dir = BASE_DIR / "build" / stem

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--distpath",
        str(EXPORTS_DIR),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--name",
        stem,
        str(py_path),
    ]
    # Include templates directory if flow references any templates
    templates_dir = BASE_DIR / "assets" / "templates"
    if templates_dir.exists() and any(templates_dir.iterdir()):
        cmd.extend(["--add-data", f"{templates_dir};assets/templates"])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except Exception as exc:
        return {"ok": False, "error": f"PyInstaller 调用失败: {exc}"}

    exe_path = EXPORTS_DIR / f"{stem}.exe"
    if proc.returncode != 0 or not exe_path.exists():
        tail = (proc.stderr or proc.stdout or "")[-1200:]
        return {"ok": False, "error": f"打包失败:\n{tail}"}

    return {
        "ok": True,
        "path": str(exe_path),
        "filename": exe_path.name,
        "py_path": str(py_path),
    }
