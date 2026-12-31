"""Build a self-contained Win10 portable distribution (no Python required on target PCs).

Produces:
    dist/FlowScriptStudio/                (portable folder ready to run)
    dist/FlowScriptStudio_Win10_Portable.zip (zip archive ready to share / upload to GitHub Releases)
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
PORTABLE_DIR = DIST_DIR / "FlowScriptStudio"
BUILD_DIR = ROOT / "build" / "portable_app"
ZIP_PATH = DIST_DIR / "FlowScriptStudio_Win10_Portable.zip"


def build_exe() -> None:
    if PORTABLE_DIR.exists():
        shutil.rmtree(PORTABLE_DIR)
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "FlowScriptStudio",
        "--icon",
        str(ROOT / "assets" / "app_icon.ico"),
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR),
        "--specpath",
        str(BUILD_DIR),
        "--add-data",
        f"{ROOT / 'web'};web",
        "--collect-all",
        "webview",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "clr_loader",
        "--collect-all",
        "rapidocr_onnxruntime",
        "--hidden-import",
        "core.screen_tools",
        "--hidden-import",
        "pynput.keyboard._win32",
        "--hidden-import",
        "pynput.mouse._win32",
        "--hidden-import",
        "PIL._tkinter_finder",
        "--hidden-import",
        "tkinter",
        "--hidden-import",
        "win32gui",
        "--hidden-import",
        "win32con",
        "--hidden-import",
        "win32api",
        "--exclude-module",
        "PyInstaller",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "scipy",
        str(ROOT / "app.py"),
    ]

    print("[1/3] Running PyInstaller to build portable FlowScriptStudio.exe ...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        raise RuntimeError(f"PyInstaller failed with exit code {proc.returncode}")


def populate_portable_extras() -> None:
    print("[2/3] Copying starter flows, icon, and portable helper scripts ...")
    flows_dst = PORTABLE_DIR / "flows"
    flows_dst.mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "flows").glob("demo_*.json"):
        shutil.copy2(f, flows_dst / f.name)

    (PORTABLE_DIR / "assets" / "templates").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "assets" / "app_icon.ico", PORTABLE_DIR / "assets" / "app_icon.ico")
    (PORTABLE_DIR / "exports").mkdir(parents=True, exist_ok=True)

    # Helper script: create desktop shortcut on ANY Win10/11 target PC
    shortcut_bat = PORTABLE_DIR / "创建桌面快捷方式.bat"
    shortcut_bat.write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        'set "DIR=%~dp0"\r\n'
        'powershell -NoProfile -Command "'
        "$ws=New-Object -ComObject WScript.Shell; "
        "$lnk=Join-Path ([Environment]::GetFolderPath('Desktop')) 'FlowScript Studio.lnk'; "
        "$sc=$ws.CreateShortcut($lnk); "
        "$sc.TargetPath='%DIR%FlowScriptStudio.exe'; "
        "$sc.WorkingDirectory='%DIR%'; "
        "$sc.IconLocation='%DIR%assets\\app_icon.ico,0'; "
        "$sc.Description='FlowScript Studio 可视化控制脚本编译器'; "
        '$sc.Save()"\r\n'
        "echo 已在桌面创建 FlowScript Studio 快捷方式！\r\n"
        "timeout /t 2 >nul\r\n",
        encoding="utf-8",
    )

    readme_txt = PORTABLE_DIR / "使用说明.txt"
    readme_txt.write_text(
        "FlowScript Studio — Win10 免安装绿色便携版\r\n"
        "========================================\r\n\r\n"
        "1. 无需安装 Python 或任何环境，解压到任意英文/中文目录即可使用。\r\n"
        "2. 直接双击 FlowScriptStudio.exe 打开桌面编辑器。\r\n"
        "3. 可双击「创建桌面快捷方式.bat」把图标一键放到桌面。\r\n"
        "4. 常用快捷键：\r\n"
        "   - F5  : 运行当前流程\r\n"
        "   - F10 : 全局紧急停止（任何窗口下生效）\r\n"
        "   - Ctrl+S : 保存流程到 flows/ 目录\r\n"
        "   - 右键画布 : 快速搜索插入节点\r\n\r\n"
        "5. FlyButter + FlyLan 联动模式（局域网副机执行器，零占主力机与云服务器 CPU）：\r\n"
        "   - 在界面顶部点击主机图标 -> 填入 FlyButter「自动脚本」插件地址与令牌，打开后台副机执行器。\r\n"
        "   - 或无界面命令行常驻运行：\r\n"
        "     FlowScriptStudio.exe --flybutter-runner --fb-server \"https://你的中心/p/flow.script\" --fb-token \"你的令牌\"\r\n\r\n"
        "6. 命令行静默运行单个流程（可用于定时任务/一键双击）：\r\n"
        "   FlowScriptStudio.exe --run-flow flows\\demo_notepad.json\r\n\r\n"
        "7. 如需浏览器模式打开：\r\n"
        "   FlowScriptStudio.exe --web\r\n",
        encoding="utf-8",
    )


def make_zip() -> None:
    print(f"[3/3] Creating portable archive -> {ZIP_PATH} ...")
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(PORTABLE_DIR.rglob("*")):
            if file_path.is_file():
                arcname = Path("FlowScriptStudio") / file_path.relative_to(PORTABLE_DIR)
                zf.write(file_path, arcname)
    size_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    print(f"[DONE] Portable package ready: {ZIP_PATH} ({size_mb:.1f} MB)")


if __name__ == "__main__":
    build_exe()
    populate_portable_extras()
    make_zip()
