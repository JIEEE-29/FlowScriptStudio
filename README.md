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

## 快速启动

1. 安装依赖（Python 3.10+）：
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```
2. 启动桌面窗口：
   - 双击 `launch_desktop.vbs`（无黑框静默启动原生桌面窗口）
   - 或命令行运行：
     ```powershell
     .\.venv\Scripts\python.exe app.py
     ```
   - 浏览器模式调试：
     ```powershell
     .\.venv\Scripts\python.exe app.py --web
     ```
