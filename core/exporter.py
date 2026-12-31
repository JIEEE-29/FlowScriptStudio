"""Export compiled Python scripts and optionally bundle standalone Windows .exe via PyInstaller."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from core.compiler import compile_graph_to_python
from core.paths import APP_DIR, EXPORTS_DIR, IS_FROZEN, TEMPLATES_DIR

BASE_DIR = APP_DIR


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


def _find_python_with_pyinstaller() -> str | None:
    if not IS_FROZEN:
        return sys.executable
    candidates = []
    # Also check dev .venv if running portable build inside workspace
    for parent in (APP_DIR, APP_DIR.parent, APP_DIR.parent.parent):
        vpy = parent / ".venv" / "Scripts" / "python.exe"
        if vpy.exists():
            candidates.append(str(vpy))
    sys_py = shutil.which("python")
    if sys_py:
        candidates.append(sys_py)
    for py in candidates:
        try:
            chk = subprocess.run([py, "-c", "import PyInstaller"], capture_output=True, timeout=10)
            if chk.returncode == 0:
                return py
        except Exception:
            continue
    return None


def build_standalone_exe(graph: dict[str, Any]) -> dict[str, Any]:
    exp = export_python_script(graph)
    if not exp["ok"]:
        return exp

    py_path = Path(exp["path"])
    stem = py_path.stem

    py_exe = _find_python_with_pyinstaller()
    if not py_exe:
        # In portable mode on a PC without Python/PyInstaller, export a 1-click runner using FlowScriptStudio.exe --run-flow
        flow_json = EXPORTS_DIR / f"{stem}.flow.json"
        flow_json.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
        runner_bat = EXPORTS_DIR / f"运行_{stem}.bat"
        runner_bat.write_text(
            f'@echo off\r\ncd /d "{APP_DIR}"\r\nstart "" "{sys.executable}" --run-flow "{flow_json}"\r\n',
            encoding="gbk",
            errors="ignore",
        )
        return {
            "ok": True,
            "path": str(runner_bat),
            "filename": runner_bat.name,
            "py_path": str(py_path),
            "note": "绿色版已生成一键双击启动脚本（本机未装 Python/PyInstaller）",
        }

    code_text = py_path.read_text(encoding="utf-8")
    build_dir = BASE_DIR / "build" / stem
    cmd = [
        py_exe,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--distpath",
        str(EXPORTS_DIR),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
        "--name",
        stem,
    ]
    icon_file = BASE_DIR / "assets" / "app_icon.ico"
    if icon_file.exists():
        cmd.extend(["--icon", str(icon_file)])
    if "rapidocr_onnxruntime" in code_text:
        cmd.extend(["--collect-all", "rapidocr_onnxruntime"])
    if "win32gui" in code_text:
        cmd.extend(["--hidden-import", "win32gui", "--hidden-import", "win32con", "--hidden-import", "win32api", "--hidden-import", "win32process"])
    if "cv2" in code_text:
        cmd.extend(["--hidden-import", "cv2", "--hidden-import", "numpy", "--hidden-import", "mss"])
    if TEMPLATES_DIR.exists() and any(TEMPLATES_DIR.iterdir()):
        cmd.extend(["--add-data", f"{TEMPLATES_DIR};assets/templates"])
    cmd.append(str(py_path))

    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_FROZEN else 0
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300, creationflags=creationflags)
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
