"""FlowAgent — Ultra-lightweight Windows controlled-PC agent for FlowScript Studio.

Zero OCR, zero OpenCV, zero NumPy, zero Flask, zero GUI rendering.
Idles at ~0.0% CPU and ~20 MB RAM. Only responds to on-demand LAN commands
from the controller PC (FlowScript Studio / FlyButter).

Usage:
    python agent/remote_agent.py --port 19876 --token mysecret
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

AGENT_VERSION = "1.0.0"

# Guard None streams in PyInstaller --windowed mode
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def ensure_dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


ensure_dpi_aware()

AGENT_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def _resolve_path(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (AGENT_DIR / p)


def _list_processes() -> list[dict[str, Any]]:
    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (0, -1, ctypes.c_void_p(-1).value):
        return []
    counts: dict[str, dict[str, Any]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile.strip()
            pid = int(entry.th32ProcessID)
            if name and pid > 4:
                key = name.lower()
                if key not in counts:
                    counts[key] = {"name": name, "pids": [pid], "count": 1}
                else:
                    counts[key]["pids"].append(pid)
                    counts[key]["count"] += 1
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return sorted(counts.values(), key=lambda x: x["name"].lower())


def _check_process(process_name: str, match_mode: str = "exact", action_if_found: str = "none") -> dict[str, Any]:
    target = process_name.strip().lower()
    if not target:
        return {"exists": False, "pids": [], "name": ""}
    target_exe = target if target.endswith(".exe") else f"{target}.exe"
    matched_pids: list[int] = []
    matched_name = ""
    for proc in _list_processes():
        pname = proc["name"].lower()
        hit = (pname == target or pname == target_exe) if match_mode == "exact" else (target in pname)
        if hit:
            matched_pids.extend(proc["pids"])
            if not matched_name:
                matched_name = proc["name"]
    if not matched_pids:
        return {"exists": False, "pids": [], "name": ""}
    if action_if_found == "kill":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for pid in matched_pids:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=creationflags, timeout=10)
    return {"exists": True, "pids": matched_pids, "pid": matched_pids[0], "name": matched_name, "count": len(matched_pids)}


def _list_windows() -> list[dict[str, Any]]:
    import win32gui
    import win32process

    pid_name: dict[int, str] = {}
    for proc in _list_processes():
        for pid in proc["pids"]:
            pid_name[pid] = proc["name"]

    wins: list[dict[str, Any]] = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd).strip()
            if title:
                rect = win32gui.GetWindowRect(hwnd)
                w, h = rect[2] - rect[0], rect[3] - rect[1]
                if w > 0 and h > 0:
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    except Exception:
                        pid = 0
                    wins.append({
                        "hwnd": hwnd,
                        "title": title,
                        "pid": pid,
                        "process_name": pid_name.get(pid, ""),
                        "x": rect[0],
                        "y": rect[1],
                        "width": w,
                        "height": h,
                    })

    win32gui.EnumWindows(cb, None)
    return wins


def _control_window(data: dict[str, Any]) -> dict[str, Any]:
    import win32con
    import win32gui

    kw = str(data.get("title_keyword", "")).strip().lower()
    action = str(data.get("win_action") or data.get("action") or "activate")
    match_by = str(data.get("match_by") or "title")
    if not kw:
        return {"found": False, "title": ""}
    kw_exe = kw if kw.endswith(".exe") else f"{kw}.exe"

    target_hwnd = None
    target_title = ""
    for w in _list_windows():
        if match_by == "process":
            pname = (w.get("process_name") or "").lower()
            hit = bool(pname) and (pname == kw or pname == kw_exe or kw in pname)
        else:
            hit = kw in w["title"].lower()
        if hit:
            target_hwnd = w["hwnd"]
            target_title = w["title"]
            break

    if target_hwnd is None:
        return {"found": False, "title": ""}

    if action == "is_foreground":
        is_fg = win32gui.GetForegroundWindow() == target_hwnd
        return {"found": is_fg, "title": target_title, "hwnd": target_hwnd, "is_foreground": is_fg}

    if action in ("activate", "topmost"):
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE if win32gui.IsIconic(target_hwnd) else win32con.SW_SHOW)
        try:
            ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
            win32gui.SetForegroundWindow(target_hwnd)
        except Exception:
            win32gui.BringWindowToTop(target_hwnd)
        if action == "topmost":
            win32gui.SetWindowPos(
                target_hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
    elif action == "untopmost":
        win32gui.SetWindowPos(
            target_hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
    elif action == "maximize":
        win32gui.ShowWindow(target_hwnd, win32con.SW_MAXIMIZE)
    elif action == "minimize":
        win32gui.ShowWindow(target_hwnd, win32con.SW_MINIMIZE)
    elif action == "restore":
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
    elif action == "move_resize":
        rect = win32gui.GetWindowRect(target_hwnd)
        x = data.get("x")
        y = data.get("y")
        w = data.get("width")
        h = data.get("height")
        nx = rect[0] if x is None else int(x)
        ny = rect[1] if y is None else int(y)
        nw = (rect[2] - rect[0]) if w is None else int(w)
        nh = (rect[3] - rect[1]) if h is None else int(h)
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
        win32gui.MoveWindow(target_hwnd, nx, ny, nw, nh, True)
    elif action == "close":
        win32gui.PostMessage(target_hwnd, win32con.WM_CLOSE, 0, 0)

    return {"found": True, "title": target_title, "hwnd": target_hwnd}


def _snap_png_b64(region: list[int] | None) -> dict[str, Any]:
    import mss
    import mss.tools

    with mss.mss() as sct:
        if not region:
            mon = sct.monitors[1]
        else:
            x, y, w, h = (int(v) for v in region)
            mon = {"left": x, "top": y, "width": w, "height": h}
        shot = sct.grab(mon)
        png_bytes = mss.tools.to_png(shot.rgb, shot.size, level=3)
        return {
            "png_b64": base64.b64encode(png_bytes).decode("ascii"),
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "width": int(shot.size.width),
            "height": int(shot.size.height),
        }


def _check_pixel(x: int, y: int, color: str, tolerance: int = 15) -> dict[str, Any]:
    import mss

    h = color.strip().lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Invalid HEX color: {color}")
    tr, tg, tb = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    with mss.mss() as sct:
        shot = sct.grab({"left": int(x), "top": int(y), "width": 1, "height": 1})
        b, g, r = shot.raw[0], shot.raw[1], shot.raw[2]
    actual = f"#{r:02X}{g:02X}{b:02X}"
    matched = abs(r - tr) <= tolerance and abs(g - tg) <= tolerance and abs(b - tb) <= tolerance
    return {"matched": matched, "actual": actual, "target": f"#{h.upper()}"}


def _handle_input(data: dict[str, Any]) -> dict[str, Any]:
    import pyautogui

    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0.02
    act = data.get("action")

    if act == "mouse_move":
        pyautogui.moveTo(int(data["x"]), int(data["y"]), duration=max(0.0, float(data.get("duration", 0.2))))
    elif act == "mouse_click":
        x, y = data.get("x"), data.get("y")
        if x is not None and y is not None:
            pyautogui.moveTo(int(x), int(y), duration=max(0.0, float(data.get("duration", 0.12))))
        pyautogui.click(button=str(data.get("button", "left")), clicks=max(1, int(data.get("clicks", 1))), interval=0.06)
    elif act == "mouse_drag":
        pyautogui.moveTo(int(data["start_x"]), int(data["start_y"]), duration=0.1)
        pyautogui.dragTo(
            int(data["end_x"]), int(data["end_y"]),
            duration=max(0.05, float(data.get("duration", 0.35))),
            button=str(data.get("button", "left")),
        )
    elif act == "mouse_scroll":
        x, y = data.get("x"), data.get("y")
        amt = int(data.get("amount", -360))
        if x is not None and y is not None:
            pyautogui.scroll(amt, x=int(x), y=int(y))
        else:
            pyautogui.scroll(amt)
    elif act == "key_press":
        keys = str(data.get("keys", "enter"))
        presses = max(1, int(data.get("presses", 1)))
        interval = max(0.0, float(data.get("interval", 0.05)))
        parts = [k.strip().lower() for k in keys.replace(" ", "").split("+") if k.strip()]
        if len(parts) > 1:
            for i in range(presses):
                pyautogui.hotkey(*parts)
                if i < presses - 1 and interval > 0:
                    time.sleep(interval)
        elif parts:
            pyautogui.press(parts[0], presses=presses, interval=interval)
    elif act == "type_text":
        text = str(data.get("text", ""))
        mode = str(data.get("mode", "paste"))
        press_enter = bool(data.get("press_enter", False))
        if mode == "paste":
            import pyperclip
            try:
                old_clip = pyperclip.paste()
            except Exception:
                old_clip = None
            pyperclip.copy(text)
            time.sleep(0.04)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.06)
            if old_clip is not None:
                try:
                    pyperclip.copy(old_clip)
                except Exception:
                    pass
        else:
            pyautogui.write(text, interval=0.02)
        if press_enter:
            time.sleep(0.03)
            pyautogui.press("enter")
    else:
        raise ValueError(f"Unknown input action: {act}")
    return {"done": True}


def _handle_file(data: dict[str, Any]) -> dict[str, Any]:
    act = data.get("action", "rw")
    p = _resolve_path(str(data.get("file_path", "")))
    if act == "rw":
        mode = str(data.get("mode", "read"))
        if mode == "read":
            if not p.exists():
                raise FileNotFoundError(f"文件不存在: {p}")
            return {"content": p.read_text(encoding="utf-8-sig")}
        p.parent.mkdir(parents=True, exist_ok=True)
        content = str(data.get("content", ""))
        if mode == "write":
            p.write_text(content, encoding="utf-8")
            return {"content": content}
        if mode == "append":
            with p.open("a", encoding="utf-8") as f:
                f.write(content + "\n")
            return {"content": content}
        raise ValueError(f"Unsupported file mode: {mode}")

    if act == "read_ext_txt":
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": f"远程未找到 TXT 文件: {p}", "path": str(p)}
        raw_bytes = p.read_bytes()
        text = None
        for enc in ("utf-8-sig", "gbk", "gb18030", "utf-16"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = raw_bytes.decode("utf-8", errors="replace")
        pmode = str(data.get("parse_mode", "whole"))
        strip_ws = bool(data.get("strip_whitespace", True))
        if pmode == "whole":
            return {"ok": True, "value": text.strip() if strip_ws else text, "path": str(p), "line_count": len(text.splitlines())}
        if pmode == "line":
            lines = [ln.strip() if strip_ws else ln for ln in text.splitlines()]
            if strip_ws:
                lines = [ln for ln in lines if ln != ""]
            idx = int(data.get("line_index", 1))
            if idx < 1 or idx > len(lines):
                return {"ok": False, "error": f"第 {idx} 行超出范围（共 {len(lines)} 行）", "path": str(p)}
            return {"ok": True, "value": lines[idx - 1], "path": str(p), "line_count": len(lines), "index": idx}
        if pmode == "kv":
            kv: dict[str, str] = {}
            for raw_ln in text.splitlines():
                ln = raw_ln.strip()
                if not ln or ln.startswith("#") or ln.startswith("//"):
                    continue
                sep = "=" if "=" in ln else (":" if ":" in ln else ("：" if "：" in ln else None))
                if not sep:
                    continue
                k, v = ln.split(sep, 1)
                k = k.strip()
                if k:
                    kv[k] = v.strip() if strip_ws else v
            return {"ok": bool(kv), "kv": kv, "path": str(p), "keys": list(kv.keys())}
    raise ValueError(f"Unknown file action: {act}")


def make_handler(expected_token: str):
    class AgentHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _auth_ok(self) -> bool:
            if not expected_token:
                return True
            tok = self.headers.get("X-Flow-Token", "").strip()
            if not tok:
                auth = self.headers.get("Authorization", "")
                if auth.lower().startswith("bearer "):
                    tok = auth[7:].strip()
            return tok == expected_token

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8-sig"))

        def do_GET(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._send_json(401, {"ok": False, "error": "Unauthorized (invalid token)"})
                return
            if self.path == "/agent/ping":
                import mss
                with mss.mss() as sct:
                    mon = sct.monitors[1]
                    sw, sh = int(mon["width"]), int(mon["height"])
                self._send_json(200, {
                    "ok": True,
                    "hostname": socket.gethostname(),
                    "screen_width": sw,
                    "screen_height": sh,
                    "agent_version": AGENT_VERSION,
                })
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._send_json(401, {"ok": False, "error": "Unauthorized (invalid token)"})
                return
            try:
                data = self._read_json()
                path = self.path.split("?", 1)[0]

                if path == "/agent/snap":
                    res = _snap_png_b64(data.get("region"))
                    self._send_json(200, {"ok": True, **res})
                elif path == "/agent/pixel":
                    res = _check_pixel(int(data["x"]), int(data["y"]), str(data["color"]), int(data.get("tolerance", 15)))
                    self._send_json(200, {"ok": True, **res})
                elif path == "/agent/input":
                    res = _handle_input(data)
                    self._send_json(200, {"ok": True, **res})
                elif path == "/agent/process":
                    act = data.get("action", "check")
                    if act == "list":
                        self._send_json(200, {"ok": True, "processes": _list_processes()})
                    else:
                        res = _check_process(
                            str(data.get("process_name", "")),
                            str(data.get("match_mode", "exact")),
                            str(data.get("action_if_found", "none")),
                        )
                        self._send_json(200, {"ok": True, **res})
                elif path == "/agent/window":
                    act = data.get("action", "control")
                    if act == "list":
                        self._send_json(200, {"ok": True, "windows": _list_windows()})
                    else:
                        res = _control_window(data)
                        self._send_json(200, {"ok": True, **res})
                elif path == "/agent/launch":
                    target = str(data.get("target", "")).strip()
                    args = str(data.get("args", "")).strip()
                    if not target:
                        raise ValueError("启动目标不能为空")
                    if re.match(r"^https?://", target, re.IGNORECASE):
                        webbrowser.open(target)
                    elif args:
                        subprocess.Popen(f'"{target}" {args}', shell=True)
                    else:
                        try:
                            os.startfile(target)
                        except Exception:
                            subprocess.Popen(target, shell=True)
                    self._send_json(200, {"ok": True})
                elif path == "/agent/command":
                    cmd = str(data.get("command", ""))
                    timeout = max(1.0, float(data.get("timeout", 15.0)))
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    proc = subprocess.run(
                        ["powershell", "-NoProfile", "-Command", cmd],
                        capture_output=True, text=True, timeout=timeout, creationflags=creationflags,
                    )
                    out = (proc.stdout or "").strip()
                    err = (proc.stderr or "").strip()
                    self._send_json(200, {"ok": True, "returncode": proc.returncode, "output": out if out else err})
                elif path == "/agent/clipboard":
                    import pyperclip
                    if data.get("mode") == "write":
                        pyperclip.copy(str(data.get("text", "")))
                        self._send_json(200, {"ok": True, "text": str(data.get("text", ""))})
                    else:
                        self._send_json(200, {"ok": True, "text": str(pyperclip.paste() or "")})
                elif path == "/agent/file":
                    res = _handle_file(data)
                    if "ok" not in res:
                        res = {"ok": True, **res}
                    self._send_json(200, res)
                else:
                    self._send_json(404, {"ok": False, "error": f"Unknown endpoint: {path}"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    return AgentHandler


def create_server(host: str = "0.0.0.0", port: int = 19876, token: str = "") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(token))


def main() -> None:
    cfg_file = AGENT_DIR / "agent_config.json"
    cfg: dict[str, Any] = {}
    if cfg_file.exists():
        try:
            cfg = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        except Exception:
            cfg = {}

    parser = argparse.ArgumentParser(description="FlowAgent — Ultra-light LAN execution agent")
    parser.add_argument("--host", default=cfg.get("host", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(cfg.get("port", 19876)))
    parser.add_argument("--token", default=str(cfg.get("token", "")))
    args = parser.parse_args()

    srv = create_server(args.host, args.port, args.token)
    print(f"[FlowAgent v{AGENT_VERSION}] Listening on http://{args.host}:{args.port} (hostname={socket.gethostname()}, auth={'ON' if args.token else 'OFF'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
