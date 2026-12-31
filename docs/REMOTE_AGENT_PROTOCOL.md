# FlowScript Studio 远程被控端 HTTP 协议（FlyLan 对接规范）

FlowScript Studio 支持 **「控制机（副机）集中跑 `.json` 流程 + OCR/OpenCV 视觉计算，被控机零视觉极轻执行」** 模式。

默认由本仓库自带的超轻 `FlowAgent.exe` 实现；如果你的局域网电脑已经安装了 **FlyLan (`flylan-agent`)**，只需在 `flylan-agent` 或 `flylan-plugin` 代理层实现以下相同的 9 个极简 HTTP JSON 接口，即可让 FlowScript Studio 直接无缝控制 FlyLan 纳管的所有 Windows 电脑。

## 鉴权
请求头可选携带 `X-Flow-Token: <token>` 或 `Authorization: Bearer <token>`。

## 接口列表

| 方法 | 路径 | 请求体 JSON | 返回 JSON | 说明 |
|---|---|---|---|---|
| `GET` | `/agent/ping` | - | `{"ok": true, "hostname": "PC-01", "screen_width": 1920, "screen_height": 1080}` | 连通性检测与分辨率 |
| `POST` | `/agent/snap` | `{"region": [x, y, w, h] \| null}` | `{"ok": true, "png_b64": "...", "left": x, "top": y, "width": w, "height": h}` | 按需抓无损 PNG（建议只抓小区域，3~5 KB） |
| `POST` | `/agent/pixel` | `{"x": 100, "y": 200, "color": "#FFFFFF", "tolerance": 15}` | `{"ok": true, "matched": true, "actual": "#FFFFFF"}` | 毫秒级单像素比色 |
| `POST` | `/agent/input` | `{"action": "mouse_move\|mouse_click\|mouse_drag\|mouse_scroll\|key_press\|type_text", ...}` | `{"ok": true}` | 键鼠操作与中文粘贴 |
| `POST` | `/agent/process` | `{"action": "list\|check", "process_name": "NASA.exe", "match_mode": "exact", "action_if_found": "none\|kill"}` | `{"ok": true, "exists": true, "pid": 1234, "count": 1}` | 查/杀进程或列举进程 |
| `POST` | `/agent/window` | `{"action": "list\|control", "title_keyword": "...", "match_by": "title\|process", "win_action": "activate\|topmost\|untopmost\|is_foreground\|maximize\|minimize\|close\|move_resize"}` | `{"ok": true, "found": true, "title": "..."}` | 窗口检测、置顶与控制 |
| `POST` | `/agent/launch` | `{"target": "notepad.exe", "args": ""}` | `{"ok": true}` | 在用户桌面会话启动程序/网页 |
| `POST` | `/agent/command` | `{"command": "...", "timeout": 15}` | `{"ok": true, "returncode": 0, "output": "..."}` | 运行 PowerShell 命令 |
| `POST` | `/agent/clipboard` | `{"mode": "read\|write", "text": "..."}` | `{"ok": true, "text": "..."}` | 读写被控机剪贴板 |
| `POST` | `/agent/file` | `{"action": "rw\|read_ext_txt", ...}` | `{"ok": true, ...}` | 读写文件或读取外部 TXT |

## 控制机多机并发 Runner API（供 FlyButter 网页直接下发）

当 FlowScript Studio 运行在控制机（副机）上时，除可视化编辑器外，还对外暴露以下 REST 接口，供 FlyButter 网页端直接下发 `.json` 流程和参数表单：

- `POST /api/runner/start`
  ```json
  {
    "flowId": "demo_login_txt",
    "target": { "url": "http://192.168.1.50:19876", "token": "" },
    "vars": { "账号": "user01", "密码": "pass123" }
  }
  ```
  返回 `{"ok": true, "jobId": "job_xxx"}`（也可直接传 `"graph": {...}` 代替 `flowId`）。
- `GET /api/runner/jobs`：查看所有正在运行和最近完成的远程任务、状态、最新日志与变量快照。
- `POST /api/runner/stop/<jobId>`：立即强停指定任务。
