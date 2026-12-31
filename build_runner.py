"""Build standalone headless FlowRunner for Windows (FlowRunner_Win10.zip).

Strips all desktop-editor & local-input dependencies (Flask, pywebview,
pythonnet/.NET, tkinter, pyautogui, pynput, mss, pywin32, web assets) so the
packaged executor is lightweight, silent, and ready to upload directly to the
FlyButter `flow.script` plugin for zero-touch remote deployment via FlyLan.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from core.version import RUNNER_VERSION

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build" / "runner"
APP_NAME = "FlowRunner"
OUT_DIR = DIST_DIR / APP_NAME
ZIP_PATH = DIST_DIR / f"{APP_NAME}_Win10.zip"

EXCLUDES = [
    # Editor web server & desktop WebView
    "flask",
    "werkzeug",
    "jinja2",
    "click",
    "itsdangerous",
    "blinker",
    "webview",
    "pywebview",
    "pythonnet",
    "clr",
    "clr_loader",
    "bottle",
    "proxy_tools",
    # GUI & local-only input/capture packages (FlowRunner drives FlyLan remotely)
    "tkinter",
    "_tkinter",
    "tcl",
    "tk",
    "pynput",
    "pyautogui",
    "pyscreeze",
    "pytweening",
    "pymsgbox",
    "pygetwindow",
    "mouseinfo",
    "pyrect",
    "mss",
    "pyperclip",
    "win32gui",
    "win32con",
    "win32api",
    "win32process",
    "win32clipboard",
    "pywintypes",
    "pythoncom",
    "psutil",
    # Unused scientific / test / build tooling
    "PyInstaller",
    "matplotlib",
    "scipy",
    "pandas",
    "IPython",
    "pytest",
    "unittest",
    "pydoc",
]

HIDDEN_IMPORTS = [
    "cv2",
    "numpy",
    "PIL",
    "PIL.Image",
    "rapidocr_onnxruntime",
    "onnxruntime",
    "pyclipper",
    "shapely",
    "yaml",
    "core.flybutter_driver",
    "core.flybutter_runner",
    "core.runtime",
    "core.actions",
    "core.schema",
    "core.paths",
    "core.version",
]

README_TEXT = f"""FlowRunner v{RUNNER_VERSION} — FlyButter 自动脚本无界面执行器
======================================================================

本压缩包为专用后台执行器（不含编辑器界面，仅保留流程引擎、OpenCV 找图、
RapidOCR 与 FlyLan 远程联动驱动），推荐直接上传到 FlyButter：

1. 打开 FlyButter「自动脚本 → 副机执行器」页；
2. 上传本压缩包 FlowRunner_Win10.zip；
3. 选择任意一台 FlyLan 在线电脑，点击「设为执行器」即可自动静默部署并开机自启。

手动调试用法（可选）：
  FlowRunner.exe --config runner_config.json
  FlowRunner.exe --server "https://你的中心/p/flow.script" --token "你的令牌"
"""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build() -> None:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--noconsole",
        "--name",
        APP_NAME,
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        "--specpath",
        str(BUILD_DIR),
        "--collect-data",
        "rapidocr_onnxruntime",
        "--collect-binaries",
        "onnxruntime",
        "--collect-submodules",
        "rapidocr_onnxruntime",
    ]
    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])
    for mod in EXCLUDES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(ROOT / "runner_main.py"))

    print("Running PyInstaller for FlowRunner:")
    print(" ", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    exe_path = OUT_DIR / f"{APP_NAME}.exe"
    if not exe_path.exists():
        raise RuntimeError(f"Expected {exe_path} not found after PyInstaller build")

    # Trim unused video/AVIF binaries (OpenCV videoio ffmpeg is ~39MB and never used for screenshots/template matching)
    trimmed = 0
    for pattern in ("opencv_videoio_ffmpeg*.dll", "_avif*.pyd"):
        for fp in OUT_DIR.rglob(pattern):
            try:
                trimmed += fp.stat().st_size
                fp.unlink()
            except OSError:
                pass
    if trimmed:
        print(f"Trimmed unused multimedia binaries: {trimmed / (1024 * 1024):.1f} MB")

    meta = {
        "name": APP_NAME,
        "version": RUNNER_VERSION,
        "builtAt": int(time.time() * 1000),
    }
    (OUT_DIR / "version.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "README.txt").write_text(README_TEXT, encoding="utf-8")

    # Smoke test built binary with --version and --self-test (cv2 + PIL + RapidOCR)
    chk = subprocess.run([str(exe_path), "--self-test"], capture_output=True, text=True, timeout=45, check=True)
    print(f"Binary check OK: {(chk.stdout or '').strip()}")

    print(f"Packaging {ZIP_PATH} ...")
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(OUT_DIR.rglob("*")):
            if file_path.is_file():
                # Store files directly under zip root (FlowRunner.exe, _internal/..., version.json)
                rel = file_path.relative_to(OUT_DIR)
                zf.write(file_path, arcname=str(rel).replace("\\", "/"))

    size_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    digest = _sha256(ZIP_PATH)
    print(f"Done! {ZIP_PATH} ({size_mb:.1f} MB) sha256={digest}")


if __name__ == "__main__":
    build()
