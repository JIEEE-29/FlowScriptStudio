@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [FlowScript Studio] 正在初始化 Python 环境与依赖...
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10+ 或直接下载 Releases 中的绿色便携版！
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
)
".venv\Scripts\pip.exe" install -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn -r requirements.txt
powershell -NoProfile -Command "$ws=New-Object -ComObject WScript.Shell; $sc=$ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'FlowScript Studio.lnk')); $sc.TargetPath='wscript.exe'; $sc.Arguments='\"%~dp0launch_desktop.vbs\"'; $sc.WorkingDirectory='%~dp0'; $sc.IconLocation='%~dp0assets\app_icon.ico,0'; $sc.Save()"
echo.
echo [完成] 已安装依赖并在桌面创建了 FlowScript Studio 快捷方式！
pause
