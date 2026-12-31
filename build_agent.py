"""Build ultra-light standalone FlowAgent.exe for controlled Windows PCs.

Zero OCR, zero OpenCV, zero NumPy, zero WebView2 (~12-16 MB single .exe, ~0% idle CPU).
Produces:
    dist/FlowAgent/FlowAgent.exe
    dist/FlowAgent_Win10.zip
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
AGENT_OUT_DIR = DIST_DIR / "FlowAgent"
BUILD_DIR = ROOT / "build" / "flow_agent"
ZIP_PATH = DIST_DIR / "FlowAgent_Win10.zip"


def build_agent() -> None:
    if AGENT_OUT_DIR.exists():
        shutil.rmtree(AGENT_OUT_DIR)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    AGENT_OUT_DIR.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "FlowAgent",
        "--icon",
        str(ROOT / "assets" / "app_icon.ico"),
        "--distpath",
        str(AGENT_OUT_DIR),
        "--workpath",
        str(BUILD_DIR),
        "--specpath",
        str(BUILD_DIR),
        "--hidden-import",
        "win32gui",
        "--hidden-import",
        "win32con",
        "--hidden-import",
        "win32api",
        "--hidden-import",
        "win32process",
        "--hidden-import",
        "mss",
        "--hidden-import",
        "mss.tools",
        "--hidden-import",
        "pyperclip",
        "--exclude-module",
        "cv2",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "onnxruntime",
        "--exclude-module",
        "rapidocr_onnxruntime",
        "--exclude-module",
        "webview",
        "--exclude-module",
        "pythonnet",
        "--exclude-module",
        "flask",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "PIL",
        "--exclude-module",
        "PyInstaller",
        str(ROOT / "agent" / "remote_agent.py"),
    ]
    print("[1/2] Building ultra-light FlowAgent.exe ...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"PyInstaller failed: {proc.returncode}")

    (AGENT_OUT_DIR / "agent_config.json").write_text(
        '{\n  "host": "0.0.0.0",\n  "port": 19876,\n  "token": ""\n}\n',
        encoding="utf-8",
    )
    (AGENT_OUT_DIR / "使用说明.txt").write_text(
        "FlowAgent — 被控机超轻局域网执行端（零 OCR / 零视觉 / 平时 ~0% CPU）\r\n"
        "=====================================================================\r\n\r\n"
        "1. 将本目录放到【被控电脑】上，直接双击 FlowAgent.exe 静默后台运行。\r\n"
        "2. 默认监听局域网端口 19876（可在 agent_config.json 里修改端口或设置 token 密钥）。\r\n"
        "3. 在【控制机（副机）】打开 FlowScript Studio，顶部切换到「远程主机」，填写被控机局域网 IP（如 http://192.168.1.50:19876）即可远程运行流程与拾取画面。\r\n"
        "4. 如需停止：在任务管理器中结束 FlowAgent.exe 即可。\r\n",
        encoding="utf-8",
    )

    print(f"[2/2] Zipping -> {ZIP_PATH} ...")
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(AGENT_OUT_DIR.rglob("*")):
            if fp.is_file():
                zf.write(fp, Path("FlowAgent") / fp.relative_to(AGENT_OUT_DIR))
    size_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    print(f"[DONE] FlowAgent ready: {ZIP_PATH} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    build_agent()
