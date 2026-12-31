# FlowScript Studio

轻量级 Windows 桌面可视化节点控制脚本编辑器与 Python 编译器。通过拖拽节点与连线编排自动化流程，支持实时运行高亮追踪、屏幕拾取坐标/取色/框选找图、编译导出独立 `.py` 脚本以及一键打包 `.exe`。

## 核心能力

- **简洁节点画布**：拖拽连线、右键快捷插入、缩放平移、自动布局、撤销重做。
- **键鼠与视觉识别（1A）**：
  - 鼠标移动、单击/双击/右键、拖拽、滚轮、组合键、支持中文的文本输入
  - OpenCV 模板找图定位与点击（内置框选截图存模板工具，支持高 DPI 屏幕）
  - 像素颜色检测（内置屏幕实时拾取坐标与 HEX 颜色工具）
  - 离线中英文 OCR 屏幕识字 / 找字点击（RapidOCR）
- **窗口与办公自动化（1B）**：
  - 查找、激活置顶、最大化/最小化、调整位置、关闭指定 Windows 窗口（支持一键选取当前窗口列表）
  - 启动本地程序或网页、运行 PowerShell 命令、剪贴板读写、本地 TXT/CSV 文件读写
- **可视化编译器与执行引擎**：
  - 实时将节点图编译为干净可读的独立 Python 脚本（支持 `If/Else` 分支合并、循环以及回环状态机自动切换）
  - 一键在软件内运行，画布实时高亮执行节点、显示耗时与变量表（`ctx`），全局 **`F10`** 热键随时急停
  - 支持一键导出 `.py` 或通过 PyInstaller 打包为独立 `.exe`

## 局域网双机分工模式（控制机跑脚本 + 被控机零负担）

- **被控机（主力机）**：在 Releases 下载超轻 **`FlowAgent_Win10.zip`** 解压运行 `FlowAgent.exe`（零 OCR、零 OpenCV、平时 ≈0% CPU，默认端口 `19876`，可在 `agent_config.json` 中设置端口与 Token）。
- **控制机（副机）**：打开 `FlowScriptStudio.exe`，点击顶部右侧的远程主机图标添加被控机 IP（如 `http://192.168.1.50:19876`）并选中。所有流程、OpenCV 找图、限核低占用 OCR 都在控制机运行，支持直接拾取远程画面坐标/裁图/窗口/进程。
- **多机并发 / FlyButter 对接**：详见 [docs/REMOTE_AGENT_PROTOCOL.md](docs/REMOTE_AGENT_PROTOCOL.md)。

## 快速启动

### 方式一：Win10/11 免安装绿色便携版（推荐，无需装 Python）
1. 在本仓库右侧 **Releases** 下载 `FlowScriptStudio_Win10_Portable.zip` 并解压到任意目录；
2. 直接双击 `FlowScriptStudio.exe` 打开编辑器（也可双击 `创建桌面快捷方式.bat` 一键发送到桌面）；
3. 命令行静默运行单个流程：`FlowScriptStudio.exe --run-flow flows\demo_notepad.json`。

### 方式二：源码运行 / 自行重新打包
1. 双击 `setup_windows.bat` 自动创建虚拟环境、安装依赖并添加桌面快捷方式；
2. 或手动执行：
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   .\.venv\Scripts\python.exe app.py
   ```
3. 如需自行重新打包绿色便携版：
   ```powershell
   .\.venv\Scripts\python.exe build_portable.py
   ```
