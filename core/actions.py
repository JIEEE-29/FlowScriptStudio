"""Core Windows automation actions (1A: input + vision, 1B: windows + files + system)."""

from __future__ import annotations

import ctypes
import os
import random
import re
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

# Ensure 1:1 physical pixel coordinates on Win10/11 DPI-scaled monitors
def ensure_dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


from core.paths import APP_DIR

ensure_dpi_aware()

BASE_DIR = APP_DIR
_OCR_ENGINE = None
_OCR_INIT_LOCK = threading.Lock()
_OCR_SEM = threading.Semaphore(1)


class StopRequested(Exception):
    """Raised when the user requests an immediate stop."""


def check_stop(stop_check: Callable[[], bool] | None) -> None:
    if stop_check and stop_check():
        raise StopRequested("用户触发了停止/急停")


def sleep_interruptible(seconds: float, stop_check: Callable[[], bool] | None = None) -> None:
    if seconds <= 0:
        check_stop(stop_check)
        return
    deadline = time.perf_counter() + seconds
    while True:
        check_stop(stop_check)
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        time.sleep(min(0.05, remaining))


_VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.\u4e00-\u9fff]+)\s*\}\}")


def render_template(value: Any, ctx: dict[str, Any]) -> str:
    if value is None:
        return ""
    text = str(value)
    return _VAR_PATTERN.sub(lambda m: str(ctx.get(m.group(1), "")), text)


def parse_number(value: Any, ctx: dict[str, Any], default: float = 0.0) -> float:
    rendered = render_template(value, ctx).strip()
    if not rendered:
        return default
    try:
        return float(rendered)
    except ValueError:
        return default


def parse_int_or_none(value: Any, ctx: dict[str, Any]) -> int | None:
    rendered = render_template(value, ctx).strip()
    if not rendered:
        return None
    return int(round(float(rendered)))


def parse_region(region_str: str | None, ctx: dict[str, Any] | None = None) -> tuple[int, int, int, int] | None:
    if not region_str:
        return None
    text = render_template(region_str, ctx or {}).strip()
    if not text:
        return None
    parts = [p.strip() for p in re.split(r"[,，\s]+", text) if p.strip()]
    if len(parts) != 4:
        raise ValueError(f"区域格式应为 x,y,w,h，当前为: {text}")
    x, y, w, h = (int(round(float(p))) for p in parts)
    if w <= 0 or h <= 0:
        raise ValueError(f"区域宽高必须大于 0: {text}")
    return (x, y, w, h)


def resolve_path(path_str: str) -> Path:
    p = Path(path_str)
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


def evaluate_condition(left_raw: Any, operator: str, right_raw: Any, ctx: dict[str, Any]) -> bool:
    left = render_template(left_raw, ctx)
    right = render_template(right_raw, ctx)

    if operator == "is_empty":
        return left.strip() == ""
    if operator == "not_empty":
        return left.strip() != ""
    if operator == "contains":
        return right in left
    if operator == "not_contains":
        return right not in left

    # Numeric comparison fallback when both parse as numbers
    if operator in (">", ">=", "<", "<=", "==", "!="):
        try:
            lf, rf = float(left), float(right)
            if operator == "==":
                return lf == rf
            if operator == "!=":
                return lf != rf
            if operator == ">":
                return lf > rf
            if operator == ">=":
                return lf >= rf
            if operator == "<":
                return lf < rf
            if operator == "<=":
                return lf <= rf
        except ValueError:
            pass

    if operator == "==":
        return left == right
    if operator == "!=":
        return left != right
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    raise ValueError(f"不支持的比较运算符: {operator}")


def _get_pyautogui():
    import pyautogui
    pyautogui.PAUSE = 0.02
    return pyautogui


def mouse_move(x: int, y: int, duration: float = 0.2) -> None:
    pg = _get_pyautogui()
    pg.moveTo(x, y, duration=max(0.0, duration))


def mouse_click(
    x: int | None = None,
    y: int | None = None,
    button: str = "left",
    clicks: int = 1,
    duration: float = 0.12,
) -> None:
    pg = _get_pyautogui()
    if x is not None and y is not None:
        pg.moveTo(x, y, duration=max(0.0, duration))
    pg.click(button=button, clicks=max(1, int(clicks)), interval=0.06)


def mouse_drag(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    button: str = "left",
    duration: float = 0.35,
) -> None:
    pg = _get_pyautogui()
    pg.moveTo(start_x, start_y, duration=0.1)
    pg.dragTo(end_x, end_y, duration=max(0.05, duration), button=button)


def mouse_scroll(amount: int, x: int | None = None, y: int | None = None) -> None:
    pg = _get_pyautogui()
    if x is not None and y is not None:
        pg.scroll(int(amount), x=x, y=y)
    else:
        pg.scroll(int(amount))


def key_press(keys: str, presses: int = 1, interval: float = 0.05) -> None:
    pg = _get_pyautogui()
    parts = [k.strip().lower() for k in keys.replace(" ", "").split("+") if k.strip()]
    if not parts:
        return
    count = max(1, int(presses))
    if len(parts) > 1:
        for i in range(count):
            pg.hotkey(*parts)
            if i < count - 1 and interval > 0:
                time.sleep(interval)
    else:
        pg.press(parts[0], presses=count, interval=max(0.0, interval))


def type_text(text: str, mode: str = "paste", press_enter: bool = False) -> None:
    pg = _get_pyautogui()
    if mode == "paste":
        import pyperclip
        try:
            old_clip = pyperclip.paste()
        except Exception:
            old_clip = None
        pyperclip.copy(text)
        time.sleep(0.04)
        pg.hotkey("ctrl", "v")
        time.sleep(0.06)
        if old_clip is not None:
            try:
                pyperclip.copy(old_clip)
            except Exception:
                pass
    else:
        pg.write(text, interval=0.02)
    if press_enter:
        time.sleep(0.03)
        pg.press("enter")


def capture_screen_bgr(region: tuple[int, int, int, int] | None = None):
    import mss
    import numpy as np

    with mss.mss() as sct:
        if region is None:
            monitor = sct.monitors[1]
            left, top = monitor["left"], monitor["top"]
        else:
            x, y, w, h = region
            monitor = {"left": x, "top": y, "width": w, "height": h}
            left, top = x, y
        shot = sct.grab(monitor)
        img = np.array(shot)[:, :, :3]  # BGRA -> BGR
        return img, left, top


def save_screenshot(save_path: str, region: tuple[int, int, int, int] | None = None) -> Path:
    import cv2

    out = resolve_path(save_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img, _, _ = capture_screen_bgr(region)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("编码截图失败")
    out.write_bytes(buf.tobytes())
    return out


def find_image(
    template_path: str,
    confidence: float = 0.85,
    timeout: float = 3.0,
    region: tuple[int, int, int, int] | None = None,
    click_action: str = "left",
    offset_x: int = 0,
    offset_y: int = 0,
    stop_check: Callable[[], bool] | None = None,
    grab_fn: Callable | None = None,
    click_fn: Callable | None = None,
    move_fn: Callable | None = None,
) -> dict[str, Any]:
    import cv2
    import numpy as np

    tpl_file = resolve_path(template_path)
    if not tpl_file.exists():
        raise FileNotFoundError(f"模板图片不存在: {tpl_file}")
    raw = np.fromfile(str(tpl_file), dtype=np.uint8)
    tpl = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    if tpl is None:
        raise RuntimeError(f"无法读取模板图片: {tpl_file}")
    th, tw = tpl.shape[:2]

    _grab = grab_fn or capture_screen_bgr
    _click = click_fn or mouse_click
    _move = move_fn or mouse_move

    deadline = time.perf_counter() + max(0.0, float(timeout))
    best_score = 0.0
    while True:
        check_stop(stop_check)
        screen, ox, oy = _grab(region)
        if screen.shape[0] >= th and screen.shape[1] >= tw:
            res = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            best_score = float(max_val)
            if best_score >= confidence:
                cx = ox + int(max_loc[0]) + tw // 2 + int(offset_x)
                cy = oy + int(max_loc[1]) + th // 2 + int(offset_y)
                if click_action == "left":
                    _click(cx, cy, button="left", clicks=1)
                elif click_action == "double":
                    _click(cx, cy, button="left", clicks=2)
                elif click_action == "right":
                    _click(cx, cy, button="right", clicks=1)
                elif click_action == "move":
                    _move(cx, cy, duration=0.12)
                return {"found": True, "x": cx, "y": cy, "score": round(best_score, 4)}
        if time.perf_counter() >= deadline:
            return {"found": False, "x": 0, "y": 0, "score": round(best_score, 4)}
        sleep_interruptible(0.15, stop_check)


def check_pixel(x: int, y: int, target_hex: str, tolerance: int = 15) -> dict[str, Any]:
    import mss

    h = target_hex.strip().lstrip("#")
    if len(h) != 6:
        raise ValueError(f"颜色格式应为 #RRGGBB，当前为: {target_hex}")
    tr, tg, tb = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)

    with mss.mss() as sct:
        shot = sct.grab({"left": int(x), "top": int(y), "width": 1, "height": 1})
        b, g, r = shot.raw[0], shot.raw[1], shot.raw[2]

    actual_hex = f"#{r:02X}{g:02X}{b:02X}"
    matched = (
        abs(r - tr) <= tolerance
        and abs(g - tg) <= tolerance
        and abs(b - tb) <= tolerance
    )
    return {"matched": matched, "actual": actual_hex, "target": f"#{h.upper()}"}


def _get_ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        with _OCR_INIT_LOCK:
            if _OCR_ENGINE is None:
                from rapidocr_onnxruntime import RapidOCR
                # Cap CPU threads and disable rotation classifier for fast, low-CPU desktop OCR
                _OCR_ENGINE = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, use_cls=False)
    return _OCR_ENGINE


def ocr_screen(
    region: tuple[int, int, int, int] | None = None,
    target_text: str = "",
    click_if_found: bool = False,
    grab_fn: Callable | None = None,
    click_fn: Callable | None = None,
) -> dict[str, Any]:
    _grab = grab_fn or capture_screen_bgr
    _click = click_fn or mouse_click

    img, ox, oy = _grab(region)
    with _OCR_SEM:
        engine = _get_ocr_engine()
        result, _ = engine(img)
    lines: list[str] = []
    matched_box = None

    if result:
        for item in result:
            box, txt, score = item[0], str(item[1]), float(item[2])
            lines.append(txt)
            if target_text and target_text in txt and matched_box is None:
                xs = [pt[0] for pt in box]
                ys = [pt[1] for pt in box]
                cx = ox + int(round(sum(xs) / len(xs)))
                cy = oy + int(round(sum(ys) / len(ys)))
                matched_box = (cx, cy, txt, score)

    full_text = "\n".join(lines)
    if target_text:
        if matched_box:
            cx, cy, txt, score = matched_box
            if click_if_found:
                _click(cx, cy, button="left", clicks=1)
            return {"found": True, "text": full_text, "matched_text": txt, "x": cx, "y": cy}
        return {"found": False, "text": full_text, "matched_text": "", "x": 0, "y": 0}

    return {"found": bool(full_text.strip()), "text": full_text, "matched_text": full_text, "x": 0, "y": 0}


def list_running_processes() -> list[dict[str, Any]]:
    """Fast native Win32 process enumeration via CreateToolhelp32Snapshot (zero CMD flash)."""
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


def check_process(
    process_name: str,
    match_mode: str = "exact",
    action_if_found: str = "none",
) -> dict[str, Any]:
    target = process_name.strip().lower()
    if not target:
        return {"exists": False, "pids": [], "name": ""}

    target_exe = target if target.endswith(".exe") else f"{target}.exe"
    matched_pids: list[int] = []
    matched_name = ""

    for proc in list_running_processes():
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
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True,
                creationflags=creationflags,
                timeout=10,
            )

    return {"exists": True, "pids": matched_pids, "pid": matched_pids[0], "name": matched_name, "count": len(matched_pids)}


def read_external_txt(
    file_path: str,
    parse_mode: str = "whole",
    line_index: int = 1,
    strip_whitespace: bool = True,
) -> dict[str, Any]:
    """Read an external TXT file (relative paths look next to script/exe first, UTF-8/UTF-8-BOM/GBK supported)."""
    p = resolve_path(file_path)
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"未找到外部 TXT 文件: {p}", "path": str(p)}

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

    if parse_mode == "whole":
        val = text.strip() if strip_whitespace else text
        return {"ok": True, "value": val, "path": str(p), "line_count": len(text.splitlines())}

    if parse_mode == "line":
        lines = [ln.strip() if strip_whitespace else ln for ln in text.splitlines()]
        lines = [ln for ln in lines if ln != ""] if strip_whitespace else lines
        idx = int(line_index)
        if idx < 1 or idx > len(lines):
            return {"ok": False, "error": f"第 {idx} 行超出范围（共 {len(lines)} 行）", "path": str(p), "line_count": len(lines)}
        return {"ok": True, "value": lines[idx - 1], "path": str(p), "line_count": len(lines), "index": idx}

    if parse_mode == "kv":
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
            v = v.strip() if strip_whitespace else v
            if k:
                kv[k] = v
        return {"ok": bool(kv), "kv": kv, "path": str(p), "keys": list(kv.keys())}

    raise ValueError(f"不支持的读取模式: {parse_mode}")


def list_open_windows() -> list[dict[str, Any]]:
    import win32gui
    import win32process

    pid_name: dict[int, str] = {}
    for proc in list_running_processes():
        for pid in proc["pids"]:
            pid_name[pid] = proc["name"]

    windows: list[dict[str, Any]] = []

    def enum_cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd).strip()
            if title:
                rect = win32gui.GetWindowRect(hwnd)
                w = rect[2] - rect[0]
                h = rect[3] - rect[1]
                if w > 0 and h > 0:
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    except Exception:
                        pid = 0
                    windows.append({
                        "hwnd": hwnd,
                        "title": title,
                        "pid": pid,
                        "process_name": pid_name.get(pid, ""),
                        "x": rect[0],
                        "y": rect[1],
                        "width": w,
                        "height": h,
                    })

    win32gui.EnumWindows(enum_cb, None)
    return windows


def window_control(
    title_keyword: str,
    action: str = "activate",
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    match_by: str = "title",
) -> dict[str, Any]:
    import win32con
    import win32gui

    kw = title_keyword.strip().lower()
    if not kw:
        return {"found": False, "title": ""}

    kw_exe = kw if kw.endswith(".exe") else f"{kw}.exe"
    target_hwnd = None
    target_title = ""
    for w in list_open_windows():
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
        fg = win32gui.GetForegroundWindow()
        is_fg = (fg == target_hwnd)
        return {"found": is_fg, "title": target_title, "hwnd": target_hwnd, "is_foreground": is_fg}

    if action in ("activate", "topmost"):
        if win32gui.IsIconic(target_hwnd):
            win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(target_hwnd, win32con.SW_SHOW)
        try:
            ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
            win32gui.SetForegroundWindow(target_hwnd)
        except Exception:
            win32gui.BringWindowToTop(target_hwnd)
        if action == "topmost":
            win32gui.SetWindowPos(
                target_hwnd,
                win32con.HWND_TOPMOST,
                0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
    elif action == "untopmost":
        win32gui.SetWindowPos(
            target_hwnd,
            win32con.HWND_NOTOPMOST,
            0, 0, 0, 0,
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
        nx = rect[0] if x is None else x
        ny = rect[1] if y is None else y
        nw = (rect[2] - rect[0]) if width is None else width
        nh = (rect[3] - rect[1]) if height is None else height
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
        win32gui.MoveWindow(target_hwnd, nx, ny, nw, nh, True)
    elif action == "close":
        win32gui.PostMessage(target_hwnd, win32con.WM_CLOSE, 0, 0)

    return {"found": True, "title": target_title, "hwnd": target_hwnd}


def launch_app(target: str, args: str = "", wait_seconds: float = 1.0, stop_check=None) -> None:
    t = target.strip()
    if not t:
        raise ValueError("启动目标不能为空")
    if re.match(r"^https?://", t, re.IGNORECASE):
        webbrowser.open(t)
    elif args.strip():
        subprocess.Popen(f'"{t}" {args}', shell=True)
    else:
        try:
            os.startfile(t)
        except Exception:
            subprocess.Popen(t, shell=True)
    if wait_seconds > 0:
        sleep_interruptible(wait_seconds, stop_check)


def run_command(command: str, timeout: float = 15.0) -> dict[str, Any]:
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=max(1.0, float(timeout)),
    )
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    return {"returncode": proc.returncode, "output": out if out else err}


def clipboard_op(mode: str, text: str = "") -> str:
    import pyperclip

    if mode == "write":
        pyperclip.copy(text)
        return text
    return str(pyperclip.paste() or "")


def file_rw(mode: str, file_path: str, content: str = "") -> str:
    p = resolve_path(file_path)
    if mode == "read":
        if not p.exists():
            raise FileNotFoundError(f"文件不存在: {p}")
        return p.read_text(encoding="utf-8-sig")
    p.parent.mkdir(parents=True, exist_ok=True)
    if mode == "write":
        p.write_text(content, encoding="utf-8")
        return content
    if mode == "append":
        with p.open("a", encoding="utf-8") as f:
            f.write(content + "\n")
        return content
    raise ValueError(f"不支持的文件模式: {mode}")


def delay_with_jitter(seconds: float, jitter: float = 0.0, stop_check=None) -> float:
    total = max(0.0, float(seconds))
    if jitter > 0:
        total += random.uniform(0.0, float(jitter))
    sleep_interruptible(total, stop_check)
    return total
