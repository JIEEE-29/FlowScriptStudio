"""Visual Node Graph -> Standalone Python Script Compiler.

Compiles a FlowScript Studio JSON graph into clean, readable, dependency-minimal
standalone Python code with full support for:
- Linear flows
- Conditional branches (If/Else, Find Image, Check Pixel, OCR, Window Control)
  with automatic diamond-reconvergence detection
- Structured loops (For count loop with body & done branches)
- Arbitrary cycles / state-machine loops (automatic state-machine codegen fallback)
"""

from __future__ import annotations

import ast
from collections import defaultdict
from datetime import datetime
from typing import Any

from core.schema import NODE_SCHEMAS


def _q(val: Any) -> str:
    return repr("" if val is None else str(val))


def _num(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _build_graph_maps(graph: dict[str, Any]):
    nodes = {n["id"]: n for n in graph.get("nodes", [])}
    edges = graph.get("edges", [])
    out_map: dict[str, dict[str, str]] = defaultdict(dict)
    edge_meta: dict[tuple[str, str], dict[str, Any]] = {}
    in_count: dict[str, int] = defaultdict(int)

    for e in edges:
        src = e.get("from")
        port = e.get("fromPort", "out")
        dst = e.get("to")
        if src in nodes and dst in nodes:
            out_map[src][port] = dst
            edge_meta[(src, port)] = e
            in_count[dst] += 1
    return nodes, out_map, in_count, edge_meta


def _has_cycle(start_id: str, out_map: dict[str, dict[str, str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(nid: str) -> bool:
        if nid in visiting:
            return True
        if nid in visited:
            return False
        visiting.add(nid)
        for nxt in out_map.get(nid, {}).values():
            if dfs(nxt):
                return True
        visiting.remove(nid)
        visited.add(nid)
        return False

    return dfs(start_id)


def _collect_reachable(start_id: str, out_map: dict[str, dict[str, str]]) -> set[str]:
    seen: set[str] = set()
    stack = [start_id]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for nxt in out_map.get(cur, {}).values():
            if nxt not in seen:
                stack.append(nxt)
    return seen


def _compute_ipdom(reachable: set[str], nodes: dict[str, Any], out_map: dict[str, dict[str, str]]) -> dict[str, str | None]:
    """Compute exact immediate post-dominator (merge node) for every reachable node."""
    EXIT = "__EXIT__"
    succ: dict[str, set[str]] = {}
    for nid in reachable:
        ntype = nodes[nid]["type"]
        outs = out_map.get(nid, {})
        targets: set[str] = set()
        if ntype in ("loop_count", "loop_while"):
            # A loop always finishes and continues to its 'done' edge (or exits)
            targets.add(outs["done"] if "done" in outs else EXIT)
        else:
            schema_outs = NODE_SCHEMAS.get(ntype, {}).get("outputs", [])
            if not schema_outs:
                targets.add(EXIT)
            else:
                for p in schema_outs:
                    pid = p["id"]
                    targets.add(outs[pid] if pid in outs else EXIT)
        succ[nid] = targets

    all_nodes = set(reachable) | {EXIT}
    postdom: dict[str, set[str]] = {nid: set(all_nodes) for nid in reachable}
    postdom[EXIT] = {EXIT}

    changed = True
    while changed:
        changed = False
        for nid in reachable:
            s_sets = [postdom[t] for t in succ[nid] if t in postdom]
            new_pd = {nid} | (set.intersection(*s_sets) if s_sets else {EXIT})
            if new_pd != postdom[nid]:
                postdom[nid] = new_pd
                changed = True

    ipdom: dict[str, str | None] = {}
    for nid in reachable:
        strict = postdom[nid] - {nid, EXIT}
        if not strict:
            ipdom[nid] = None
        else:
            # Closest post-dominator is the one post-dominated by all other strict post-dominators
            # (equivalently: largest postdom set among strict post-dominators)
            ipdom[nid] = max(strict, key=lambda c: len(postdom[c]))
    return ipdom


def _emit_helpers(used_types: set[str], flow_name: str, fail_safe: bool) -> list[str]:
    lines: list[str] = [
        "#!/usr/bin/env python3",
        f'"""由 FlowScript Studio 编译生成 | 流程: {flow_name} | 时间: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}"""',
        "",
        "import ctypes",
        "import os",
        "import random",
        "import re",
        "import subprocess",
        "import sys",
        "import time",
        "import webbrowser",
        "from pathlib import Path",
        "",
        "# 启用 Windows 高 DPI 物理像素坐标适配",
        "try:",
        "    ctypes.windll.shcore.SetProcessDpiAwareness(2)",
        "except Exception:",
        "    try:",
        "        ctypes.windll.user32.SetProcessDPIAware()",
        "    except Exception:",
        "        pass",
        "",
        "BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parent",
        "ctx = {}  # 运行时变量上下文",
        "",
        "def resolve_asset(p_str):",
        "    p = Path(p_str)",
        "    if p.is_absolute():",
        "        return p",
        "    candidates = [BASE_DIR / p, BASE_DIR.parent / p]",
        "    meipass = getattr(sys, '_MEIPASS', None)",
        "    if meipass:",
        "        candidates.append(Path(meipass) / p)",
        "    for c in candidates:",
        "        if c.exists():",
        "            return c",
        "    return BASE_DIR / p",
        "",
    ]

    needs_pg = bool(used_types & {"mouse_move", "mouse_click", "mouse_drag", "mouse_scroll", "key_press", "type_text", "find_image", "ocr_screen"})
    if needs_pg:
        lines += [
            "import pyautogui",
            f"pyautogui.FAILSAFE = {bool(fail_safe)}",
            "pyautogui.PAUSE = 0.02",
            "",
        ]

    lines += [
        "def tpl(text):",
        '    return re.sub(r"\\{\\{\\s*([a-zA-Z0-9_.\\u4e00-\\u9fff]+)\\s*\\}\\}", lambda m: str(ctx.get(m.group(1), "")), str(text or ""))',
        "",
        "def to_int(val):",
        "    s = tpl(val).strip()",
        "    return int(round(float(s))) if s else None",
        "",
        "def parse_region(r):",
        "    s = tpl(r).strip()",
        "    if not s:",
        "        return None",
        '    p = [int(round(float(x))) for x in re.split(r"[,，\\s]+", s) if x.strip()]',
        "    return tuple(p) if len(p) == 4 else None",
        "",
    ]

    if used_types & {"if_condition", "loop_while"}:
        lines += [
            "def eval_cond(left_raw, op, right_raw):",
            "    l, r = tpl(left_raw), tpl(right_raw)",
            '    if op == "is_empty": return l.strip() == ""',
            '    if op == "not_empty": return l.strip() != ""',
            '    if op == "contains": return r in l',
            '    if op == "not_contains": return r not in l',
            "    try:",
            "        lf, rf = float(l), float(r)",
            '        return {"==": lf == rf, "!=": lf != rf, ">": lf > rf, ">=": lf >= rf, "<": lf < rf, "<=": lf <= rf}[op]',
            "    except Exception:",
            '        return {"==": l == r, "!=": l != r, ">": l > r, ">=": l >= r, "<": l < r, "<=": l <= r}[op]',
            "",
        ]

    if "type_text" in used_types or "clipboard" in used_types:
        lines += [
            "import pyperclip",
            "",
            "def type_text_smart(text, mode='paste', press_enter=False):",
            "    if mode == 'paste':",
            "        pyperclip.copy(text)",
            "        time.sleep(0.04)",
            "        pyautogui.hotkey('ctrl', 'v')",
            "        time.sleep(0.05)",
            "    else:",
            "        pyautogui.write(text, interval=0.02)",
            "    if press_enter:",
            "        pyautogui.press('enter')",
            "",
        ]

    if "key_press" in used_types:
        lines += [
            "def send_keys(keys, presses=1, interval=0.05):",
            "    parts = [k.strip().lower() for k in keys.replace(' ', '').split('+') if k.strip()]",
            "    if not parts: return",
            "    if len(parts) > 1:",
            "        for _ in range(max(1, int(presses))):",
            "            pyautogui.hotkey(*parts)",
            "            time.sleep(interval)",
            "    else:",
            "        pyautogui.press(parts[0], presses=max(1, int(presses)), interval=interval)",
            "",
        ]

    if used_types & {"find_image", "check_pixel", "ocr_screen", "screenshot"}:
        lines += [
            "import mss",
            "import numpy as np",
            "import cv2",
            "",
            "def grab_screen(region=None):",
            "    with mss.mss() as sct:",
            "        if region is None:",
            "            mon = sct.monitors[1]",
            "        else:",
            "            mon = {'left': region[0], 'top': region[1], 'width': region[2], 'height': region[3]}",
            "        shot = sct.grab(mon)",
            "        return np.array(shot)[:, :, :3], mon['left'], mon['top']",
            "",
        ]

    if "find_image" in used_types:
        lines += [
            "def find_image_action(tpl_path, confidence=0.85, timeout=3.0, region=None, click_action='left', ox=0, oy=0, save_var='img'):",
            "    p = resolve_asset(tpl_path)",
            "    raw = np.fromfile(str(p), dtype=np.uint8)",
            "    needle = cv2.imdecode(raw, cv2.IMREAD_COLOR)",
            "    th, tw = needle.shape[:2]",
            "    deadline = time.perf_counter() + max(0.0, timeout)",
            "    while True:",
            "        scr, lx, ly = grab_screen(region)",
            "        if scr.shape[0] >= th and scr.shape[1] >= tw:",
            "            res = cv2.matchTemplate(scr, needle, cv2.TM_CCOEFF_NORMED)",
            "            _, val, _, loc = cv2.minMaxLoc(res)",
            "            if val >= confidence:",
            "                cx, cy = lx + loc[0] + tw // 2 + ox, ly + loc[1] + th // 2 + oy",
            "                ctx[f'{save_var}_x'], ctx[f'{save_var}_y'] = cx, cy",
            "                if click_action == 'left': pyautogui.click(cx, cy)",
            "                elif click_action == 'double': pyautogui.doubleClick(cx, cy)",
            "                elif click_action == 'right': pyautogui.rightClick(cx, cy)",
            "                elif click_action == 'move': pyautogui.moveTo(cx, cy, duration=0.12)",
            "                return True",
            "        if time.perf_counter() >= deadline:",
            "            return False",
            "        time.sleep(0.15)",
            "",
        ]

    if "check_pixel" in used_types:
        lines += [
            "def check_pixel_color(x, y, hex_color, tol=15):",
            "    h = hex_color.strip().lstrip('#')",
            "    tr, tg, tb = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)",
            "    with mss.mss() as sct:",
            "        shot = sct.grab({'left': x, 'top': y, 'width': 1, 'height': 1})",
            "        b, g, r = shot.raw[0], shot.raw[1], shot.raw[2]",
            "    return abs(r - tr) <= tol and abs(g - tg) <= tol and abs(b - tb) <= tol",
            "",
        ]

    if "ocr_screen" in used_types:
        lines += [
            "_ocr = None",
            "",
            "def _get_ocr():",
            "    global _ocr",
            "    if _ocr is None:",
            "        from rapidocr_onnxruntime import RapidOCR",
            "        _ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, use_cls=False)",
            "    return _ocr",
            "",
            "def ocr_action(region=None, target='', click_if_found=False, save_var='ocr_text'):",
            "    img, lx, ly = grab_screen(region)",
            "    res, _ = _get_ocr()(img)",
            "    texts, hit = [], None",
            "    for box, txt, _ in (res or []):",
            "        texts.append(txt)",
            "        if target and target in txt and hit is None:",
            "            cx = lx + int(sum(p[0] for p in box) / len(box))",
            "            cy = ly + int(sum(p[1] for p in box) / len(box))",
            "            hit = (cx, cy)",
            "    full = '\\n'.join(texts)",
            "    ctx[save_var] = full",
            "    if target:",
            "        if hit:",
            "            if click_if_found: pyautogui.click(hit[0], hit[1])",
            "            return True",
            "        return False",
            "    return bool(full.strip())",
            "",
        ]

    if "window_control" in used_types:
        lines += [
            "import win32con",
            "import win32gui",
            "import win32process",
            "",
            "def _pid_to_exe():",
            "    class _PE(ctypes.Structure):",
            "        _fields_ = [('dwSize', ctypes.c_ulong), ('cntUsage', ctypes.c_ulong), ('th32ProcessID', ctypes.c_ulong), ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', ctypes.c_ulong), ('cntThreads', ctypes.c_ulong), ('th32ParentProcessID', ctypes.c_ulong), ('pcPriClassBase', ctypes.c_long), ('dwFlags', ctypes.c_ulong), ('szExeFile', ctypes.c_wchar * 260)]",
            "    k32 = ctypes.windll.kernel32",
            "    snap = k32.CreateToolhelp32Snapshot(0x2, 0)",
            "    m = {}",
            "    try:",
            "        e = _PE(); e.dwSize = ctypes.sizeof(_PE)",
            "        ok = k32.Process32FirstW(snap, ctypes.byref(e))",
            "        while ok:",
            "            m[int(e.th32ProcessID)] = e.szExeFile.strip().lower()",
            "            ok = k32.Process32NextW(snap, ctypes.byref(e))",
            "    finally:",
            "        k32.CloseHandle(snap)",
            "    return m",
            "",
            "def win_ctrl(keyword, action='activate', x=None, y=None, w=None, h=None, match_by='title'):",
            "    kw = keyword.strip().lower()",
            "    kw_exe = kw if kw.endswith('.exe') else f'{kw}.exe'",
            "    p_map = _pid_to_exe() if match_by == 'process' else {}",
            "    found = []",
            "    def cb(hwnd, _):",
            "        if win32gui.IsWindowVisible(hwnd):",
            "            t = win32gui.GetWindowText(hwnd)",
            "            if not t: return",
            "            if match_by == 'process':",
            "                _, pid = win32process.GetWindowThreadProcessId(hwnd)",
            "                pn = p_map.get(pid, '')",
            "                if pn and (pn == kw or pn == kw_exe or kw in pn): found.append(hwnd)",
            "            elif kw and kw in t.lower(): found.append(hwnd)",
            "    win32gui.EnumWindows(cb, None)",
            "    if not found: return False",
            "    hwnd = found[0]",
            "    if action == 'is_foreground':",
            "        return win32gui.GetForegroundWindow() == hwnd",
            "    if action in ('activate', 'topmost'):",
            "        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE if win32gui.IsIconic(hwnd) else win32con.SW_SHOW)",
            "        ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)",
            "        ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)",
            "        try: win32gui.SetForegroundWindow(hwnd)",
            "        except Exception: win32gui.BringWindowToTop(hwnd)",
            "        if action == 'topmost':",
            "            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)",
            "    elif action == 'untopmost':",
            "        win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)",
            "    elif action == 'maximize': win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)",
            "    elif action == 'minimize': win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)",
            "    elif action == 'restore': win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)",
            "    elif action == 'close': win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)",
            "    elif action == 'move_resize':",
            "        r = win32gui.GetWindowRect(hwnd)",
            "        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)",
            "        win32gui.MoveWindow(hwnd, r[0] if x is None else x, r[1] if y is None else y, (r[2]-r[0]) if w is None else w, (r[3]-r[1]) if h is None else h, True)",
            "    return True",
            "",
        ]

    if "check_process" in used_types:
        lines += [
            "def check_proc(name, match_mode='exact', action='none', save_var='proc_pid'):",
            "    target = name.strip().lower()",
            "    if not target: return False",
            "    target_exe = target if target.endswith('.exe') else f'{target}.exe'",
            "    class _PE32(ctypes.Structure):",
            "        _fields_ = [('dwSize', ctypes.c_ulong), ('cntUsage', ctypes.c_ulong), ('th32ProcessID', ctypes.c_ulong), ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', ctypes.c_ulong), ('cntThreads', ctypes.c_ulong), ('th32ParentProcessID', ctypes.c_ulong), ('pcPriClassBase', ctypes.c_long), ('dwFlags', ctypes.c_ulong), ('szExeFile', ctypes.c_wchar * 260)]",
            "    k32 = ctypes.windll.kernel32",
            "    snap = k32.CreateToolhelp32Snapshot(0x2, 0)",
            "    pids = []",
            "    try:",
            "        e = _PE32(); e.dwSize = ctypes.sizeof(_PE32)",
            "        ok = k32.Process32FirstW(snap, ctypes.byref(e))",
            "        while ok:",
            "            pn = e.szExeFile.strip().lower()",
            "            hit = (pn == target or pn == target_exe) if match_mode == 'exact' else (target in pn)",
            "            if hit and e.th32ProcessID > 4: pids.append(int(e.th32ProcessID))",
            "            ok = k32.Process32NextW(snap, ctypes.byref(e))",
            "    finally:",
            "        k32.CloseHandle(snap)",
            "    if not pids: return False",
            "    if save_var: ctx[save_var] = pids[0]",
            "    if action == 'kill':",
            "        for pid in pids: subprocess.run(['taskkill', '/F', '/PID', str(pid)], capture_output=True)",
            "    return True",
            "",
        ]

    if "read_external_txt" in used_types:
        lines += [
            "def read_ext_txt(file_path, mode='whole', var_name='txt_text', line_idx=1, strip_ws=True):",
            "    p = resolve_asset(file_path)",
            "    if not p.exists() or not p.is_file(): return False",
            "    raw = p.read_bytes()",
            "    txt = None",
            "    for enc in ('utf-8-sig', 'gbk', 'gb18030', 'utf-16'):",
            "        try: txt = raw.decode(enc); break",
            "        except UnicodeDecodeError: pass",
            "    if txt is None: txt = raw.decode('utf-8', errors='replace')",
            "    if mode == 'whole':",
            "        ctx[var_name] = txt.strip() if strip_ws else txt",
            "        return True",
            "    if mode == 'line':",
            "        ls = [l.strip() if strip_ws else l for l in txt.splitlines()]",
            "        if strip_ws: ls = [l for l in ls if l != '']",
            "        i = int(line_idx)",
            "        if i < 1 or i > len(ls): return False",
            "        ctx[var_name] = ls[i - 1]",
            "        return True",
            "    if mode == 'kv':",
            "        cnt = 0",
            "        for ln in txt.splitlines():",
            "            s = ln.strip()",
            "            if not s or s.startswith('#') or s.startswith('//'): continue",
            "            sep = '=' if '=' in s else (':' if ':' in s else ('：' if '：' in s else None))",
            "            if not sep: continue",
            "            k, v = s.split(sep, 1)",
            "            k = k.strip()",
            "            if k: ctx[k] = v.strip() if strip_ws else v; cnt += 1",
            "        return cnt > 0",
            "    return False",
            "",
        ]

    return lines


def _emit_action_lines(node: dict[str, Any], indent: str) -> tuple[list[str], str | None]:
    """Return (statement_lines, branch_expr_if_conditional)."""
    ntype = node["type"]
    p = node.get("params", {})
    title = node.get("label") or NODE_SCHEMAS.get(ntype, {}).get("title", ntype)
    out: list[str] = [f"{indent}# [{title}]"]

    if ntype == "start":
        d = _num(p.get("delay_before"), 0.5)
        if d > 0:
            out.append(f"{indent}time.sleep({d})")
        return out, None

    if ntype == "delay":
        sec = _num(p.get("seconds"), 1.0)
        jit = _num(p.get("random_jitter"), 0.0)
        if jit > 0:
            out.append(f"{indent}time.sleep({sec} + random.uniform(0, {jit}))")
        else:
            out.append(f"{indent}time.sleep({sec})")
        return out, None

    if ntype == "set_var":
        vn = p.get("var_name", "var")
        vt = p.get("value_type", "text")
        val = p.get("value", "")
        if vt == "number":
            out.append(f"{indent}ctx[{_q(vn)}] = float(tpl({_q(val)}) or 0)")
        elif vt == "expr":
            expr = str(val).strip() or "None"
            out.append(f"{indent}ctx[{_q(vn)}] = {expr}")
        else:
            out.append(f"{indent}ctx[{_q(vn)}] = tpl({_q(val)})")
        return out, None

    if ntype == "log":
        msg = p.get("message", "")
        lvl = str(p.get("level", "info")).upper()
        out.append(f'{indent}print(f"[{lvl}] {{tpl({_q(msg)})}}")')
        return out, None

    if ntype == "if_condition":
        expr = f"eval_cond({_q(p.get('left', ''))}, {_q(p.get('operator', '=='))}, {_q(p.get('right', ''))})"
        return out, expr

    if ntype == "mouse_move":
        dur = _num(p.get("duration"), 0.2)
        out.append(f"{indent}pyautogui.moveTo(to_int({_q(p.get('x', '0'))}), to_int({_q(p.get('y', '0'))}), duration={dur})")
        return out, None

    if ntype == "mouse_click":
        btn = p.get("button", "left")
        clicks = int(_num(p.get("clicks"), 1))
        dur = _num(p.get("duration"), 0.12)
        x_s, y_s = str(p.get("x", "")).strip(), str(p.get("y", "")).strip()
        if x_s and y_s:
            out.append(f"{indent}pyautogui.moveTo(to_int({_q(x_s)}), to_int({_q(y_s)}), duration={dur})")
        out.append(f"{indent}pyautogui.click(button={_q(btn)}, clicks={clicks}, interval=0.06)")
        return out, None

    if ntype == "mouse_drag":
        btn = p.get("button", "left")
        dur = _num(p.get("duration"), 0.35)
        out.append(f"{indent}pyautogui.moveTo(to_int({_q(p.get('start_x', '0'))}), to_int({_q(p.get('start_y', '0'))}), duration=0.1)")
        out.append(f"{indent}pyautogui.dragTo(to_int({_q(p.get('end_x', '0'))}), to_int({_q(p.get('end_y', '0'))}), duration={dur}, button={_q(btn)})")
        return out, None

    if ntype == "mouse_scroll":
        amt = int(_num(p.get("amount"), -360))
        x_s, y_s = str(p.get("x", "")).strip(), str(p.get("y", "")).strip()
        if x_s and y_s:
            out.append(f"{indent}pyautogui.scroll({amt}, x=to_int({_q(x_s)}), y=to_int({_q(y_s)}))")
        else:
            out.append(f"{indent}pyautogui.scroll({amt})")
        return out, None

    if ntype == "key_press":
        out.append(
            f"{indent}send_keys({_q(p.get('keys', 'enter'))}, presses={int(_num(p.get('presses'), 1))}, interval={_num(p.get('interval'), 0.05)})"
        )
        return out, None

    if ntype == "type_text":
        out.append(
            f"{indent}type_text_smart(tpl({_q(p.get('text', ''))}), mode={_q(p.get('mode', 'paste'))}, press_enter={bool(p.get('press_enter', False))})"
        )
        return out, None

    if ntype == "find_image":
        expr = (
            f"find_image_action({_q(p.get('template_path', ''))}, "
            f"confidence={_num(p.get('confidence'), 0.85)}, "
            f"timeout={_num(p.get('timeout'), 3.0)}, "
            f"region=parse_region({_q(p.get('region', ''))}), "
            f"click_action={_q(p.get('click_action', 'left'))}, "
            f"ox={int(_num(p.get('offset_x'), 0))}, "
            f"oy={int(_num(p.get('offset_y'), 0))}, "
            f"save_var={_q(p.get('save_var', 'img'))})"
        )
        return out, expr

    if ntype == "check_pixel":
        expr = (
            f"check_pixel_color(to_int({_q(p.get('x', '0'))}), to_int({_q(p.get('y', '0'))}), "
            f"{_q(p.get('color', '#FFFFFF'))}, tol={int(_num(p.get('tolerance'), 15))})"
        )
        return out, expr

    if ntype == "ocr_screen":
        expr = (
            f"ocr_action(region=parse_region({_q(p.get('region', ''))}), "
            f"target=tpl({_q(p.get('target_text', ''))}), "
            f"click_if_found={bool(p.get('click_if_found', False))}, "
            f"save_var={_q(p.get('save_var', 'ocr_text'))})"
        )
        return out, expr

    if ntype == "screenshot":
        out += [
            f"{indent}_img, _, _ = grab_screen(parse_region({_q(p.get('region', ''))}))",
            f"{indent}_sp = Path(tpl({_q(p.get('save_path', 'exports/screen.png'))}))",
            f"{indent}if not _sp.is_absolute(): _sp = BASE_DIR / _sp",
            f"{indent}_sp.parent.mkdir(parents=True, exist_ok=True)",
            f"{indent}_ok, _buf = cv2.imencode('.png', _img)",
            f"{indent}_sp.write_bytes(_buf.tobytes())",
        ]
        return out, None

    if ntype == "check_process":
        expr = (
            f"check_proc(tpl({_q(p.get('process_name', ''))}), "
            f"match_mode={_q(p.get('match_mode', 'exact'))}, "
            f"action={_q(p.get('action_if_found', 'none'))}, "
            f"save_var={_q(p.get('save_var', 'proc_pid'))})"
        )
        return out, expr

    if ntype == "window_control":
        expr = (
            f"win_ctrl(tpl({_q(p.get('title_keyword', ''))}), action={_q(p.get('action', 'activate'))}, "
            f"x=to_int({_q(p.get('x', ''))}), y=to_int({_q(p.get('y', ''))}), "
            f"w=to_int({_q(p.get('width', ''))}), h=to_int({_q(p.get('height', ''))}), "
            f"match_by={_q(p.get('match_by', 'title'))})"
        )
        return out, expr

    if ntype == "launch_app":
        t = p.get("target", "")
        a = p.get("args", "")
        w = _num(p.get("wait_seconds"), 1.0)
        out += [
            f"{indent}_target = tpl({_q(t)}).strip()",
            f"{indent}_args = tpl({_q(a)}).strip()",
            f"{indent}if re.match(r'^https?://', _target, re.I): webbrowser.open(_target)",
            f"{indent}elif _args: subprocess.Popen(f'\"{{_target}}\" {{_args}}', shell=True)",
            f"{indent}else: os.startfile(_target)",
        ]
        if w > 0:
            out.append(f"{indent}time.sleep({w})")
        return out, None

    if ntype == "run_command":
        out += [
            f"{indent}_proc = subprocess.run(['powershell', '-NoProfile', '-Command', tpl({_q(p.get('command', ''))})], capture_output=True, text=True, timeout={_num(p.get('timeout'), 15.0)})",
            f"{indent}ctx[{_q(p.get('save_var', 'cmd_out'))}] = (_proc.stdout or _proc.stderr or '').strip()",
        ]
        return out, None

    if ntype == "read_external_txt":
        expr = (
            f"read_ext_txt(tpl({_q(p.get('file_path', '输入内容.txt'))}), "
            f"mode={_q(p.get('parse_mode', 'whole'))}, "
            f"var_name={_q(p.get('var_name', 'txt_text'))}, "
            f"line_idx=int(float(tpl({_q(p.get('line_index', '1'))}) or 1)), "
            f"strip_ws={bool(p.get('strip_whitespace', True))})"
        )
        return out, expr

    if ntype == "clipboard":
        if p.get("mode", "read") == "write":
            out.append(f"{indent}pyperclip.copy(tpl({_q(p.get('text', ''))}))")
        else:
            out.append(f"{indent}ctx[{_q(p.get('var_name', 'clip_text'))}] = str(pyperclip.paste() or '')")
        return out, None

    if ntype == "file_rw":
        mode = p.get("mode", "append")
        fp = p.get("file_path", "exports/output.txt")
        out += [
            f"{indent}_fp = Path(tpl({_q(fp)}))",
            f"{indent}if not _fp.is_absolute(): _fp = BASE_DIR / _fp",
        ]
        if mode == "read":
            out.append(f"{indent}ctx[{_q(p.get('var_name', 'file_text'))}] = _fp.read_text(encoding='utf-8')")
        elif mode == "write":
            out.append(f"{indent}_fp.parent.mkdir(parents=True, exist_ok=True)")
            out.append(f"{indent}_fp.write_text(tpl({_q(p.get('content', ''))}), encoding='utf-8')")
        else:
            out.append(f"{indent}_fp.parent.mkdir(parents=True, exist_ok=True)")
            out.append(f"{indent}with _fp.open('a', encoding='utf-8') as _f: _f.write(tpl({_q(p.get('content', ''))}) + '\\n')")
        return out, None

    out.append(f"{indent}pass  # 未知节点类型: {ntype}")
    return out, None


def compile_graph_to_python(graph: dict[str, Any]) -> dict[str, Any]:
    """Compile visual graph dict into standalone Python source + diagnostics."""
    nodes, out_map, _, edge_meta = _build_graph_maps(graph)
    flow_name = graph.get("name", "未命名流程")
    warnings: list[str] = []

    if not nodes:
        return {
            "ok": False,
            "code": "# 画布为空，请先从左侧添加节点并连线。\n",
            "warnings": ["画布中还没有任何节点"],
            "mode": "empty",
        }

    start_nodes = [n for n in nodes.values() if n.get("type") == "start"]
    if not start_nodes:
        return {
            "ok": False,
            "code": "# 未找到「开始」节点，请添加一个开始节点作为流程入口。\n",
            "warnings": ["缺少「开始」节点"],
            "mode": "error",
        }
    if len(start_nodes) > 1:
        warnings.append("检测到多个「开始」节点，默认从第一个开始节点编译。")

    start_node = start_nodes[0]
    start_id = start_node["id"]
    reachable = _collect_reachable(start_id, out_map)
    unreachable = len(nodes) - len(reachable)
    if unreachable > 0:
        warnings.append(f"有 {unreachable} 个节点未连接到主流程，编译时已自动忽略。")

    used_types = {nodes[nid]["type"] for nid in reachable}
    fail_safe = bool(start_node.get("params", {}).get("fail_safe", True))
    header = _emit_helpers(used_types, flow_name, fail_safe)

    cyclic = _has_cycle(start_id, out_map)
    body_lines: list[str] = ["def run_flow():"]

    if not cyclic:
        mode = "structured"
        ipdom_map = _compute_ipdom(reachable, nodes, out_map)

        def emit_chain(nid: str | None, indent: str, stop_at: str | None = None, depth: int = 0) -> None:
            if not nid or nid == stop_at or depth > 80:
                return
            node = nodes[nid]
            ntype = node["type"]
            outs = out_map.get(nid, {})

            if ntype == "loop_count":
                p = node.get("params", {})
                idx_var = p.get("index_var", "loop_i") or "loop_i"
                cnt_expr = p.get("count", "3")
                interval = _num(p.get("interval"), 0.2)
                title = node.get("label") or "次数循环"
                body_lines.append(f"{indent}# [{title}]")
                body_lines.append(f"{indent}for _idx in range(1, int(float(tpl({_q(cnt_expr)}) or 0)) + 1):")
                body_lines.append(f"{indent}    ctx[{_q(idx_var)}] = _idx")
                before_len = len(body_lines)
                if "body" in outs:
                    emit_chain(outs["body"], indent + "    ", stop_at=stop_at, depth=depth + 1)
                if len(body_lines) == before_len and interval <= 0:
                    body_lines.append(f"{indent}    pass")
                if interval > 0:
                    body_lines.append(f"{indent}    time.sleep({interval})")
                if "done" in outs:
                    emit_chain(outs["done"], indent, stop_at=stop_at, depth=depth + 1)
                return

            if ntype == "loop_while":
                p = node.get("params", {})
                op = p.get("operator", "<=")
                left_v = p.get("left", "")
                right_v = p.get("right", "")
                idx_var = p.get("index_var", "while_i") or "while_i"
                interval = _num(p.get("interval"), 0.3)
                max_iter = int(_num(p.get("max_iterations"), 0))
                title = node.get("label") or "条件循环 (While)"
                cond_code = "True" if op == "always" else f"eval_cond({_q(left_v)}, {_q(op)}, {_q(right_v)})"
                body_lines.append(f"{indent}# [{title}]")
                body_lines.append(f"{indent}_w_cnt = 0")
                body_lines.append(f"{indent}ctx.setdefault({_q(idx_var)}, 1)")
                body_lines.append(f"{indent}while {cond_code}:")
                body_lines.append(f"{indent}    _w_cnt += 1")
                if max_iter > 0:
                    body_lines.append(f"{indent}    if _w_cnt > {max_iter}:")
                    body_lines.append(f"{indent}        break")
                body_lines.append(f"{indent}    ctx[{_q(idx_var)}] = _w_cnt")
                before_len = len(body_lines)
                if "body" in outs:
                    emit_chain(outs["body"], indent + "    ", stop_at=stop_at, depth=depth + 1)
                if len(body_lines) == before_len and interval <= 0:
                    body_lines.append(f"{indent}    pass")
                if interval > 0:
                    body_lines.append(f"{indent}    time.sleep({interval})")
                if "done" in outs:
                    emit_chain(outs["done"], indent, stop_at=stop_at, depth=depth + 1)
                return

            if ntype == "break_loop":
                p = node.get("params", {})
                reason = (p.get("reason") or "").strip()
                title = node.get("label") or "跳出循环"
                body_lines.append(f"{indent}# [{title}]")
                if reason:
                    body_lines.append(f'{indent}print(f"[INFO] {{tpl({_q(reason)})}}")')
                body_lines.append(f"{indent}break")
                return

            stmts, cond_expr = _emit_action_lines(node, indent)
            body_lines.extend(stmts)

            if cond_expr is not None:
                t_nxt = outs.get("true")
                f_nxt = outs.get("false")
                merge = ipdom_map.get(nid)
                if merge == stop_at:
                    merge = None
                branch_stop = merge or stop_at

                body_lines.append(f"{indent}if {cond_expr}:")
                before_t = len(body_lines)
                if t_nxt and t_nxt != branch_stop:
                    emit_chain(t_nxt, indent + "    ", stop_at=branch_stop, depth=depth + 1)
                if len(body_lines) == before_t:
                    body_lines.append(f"{indent}    pass")

                if f_nxt and f_nxt != branch_stop:
                    else_idx = len(body_lines)
                    body_lines.append(f"{indent}else:")
                    before_f = len(body_lines)
                    emit_chain(f_nxt, indent + "    ", stop_at=branch_stop, depth=depth + 1)
                    if len(body_lines) == before_f:
                        body_lines.pop(else_idx)

                if merge and merge != stop_at:
                    emit_chain(merge, indent, stop_at=stop_at, depth=depth + 1)
                return

            if "out" in outs:
                emit_chain(outs["out"], indent, stop_at=stop_at, depth=depth + 1)

        emit_chain(start_id, "    ")
        if len(body_lines) == 1:
            body_lines.append("    pass")
    else:
        mode = "state_machine"
        warnings.append("检测到连线回环，编译器已自动切换为「状态机调度模式」生成代码。")
        body_lines += [
            f"    step = {_q(start_id)}",
            "    _loops = {}",
            "    _retries = {}",
            "    _stack = []",
            "    while step:",
        ]
        for idx, nid in enumerate(sorted(reachable)):
            node = nodes[nid]
            ntype = node["type"]
            outs = out_map.get(nid, {})
            branch_kw = "if" if idx == 0 else "elif"
            body_lines.append(f"        {branch_kw} step == {_q(nid)}:")
            if ntype == "loop_count":
                p = node.get("params", {})
                idx_var = p.get("index_var", "loop_i") or "loop_i"
                cnt_expr = p.get("count", "3")
                interval = _num(p.get("interval"), 0.2)
                body_lines += [
                    f"            _cur = _loops.get({_q(nid)}, 0) + 1",
                    f"            if _cur <= int(float(tpl({_q(cnt_expr)}) or 0)):",
                    f"                _loops[{_q(nid)}] = _cur",
                    f"                ctx[{_q(idx_var)}] = _cur",
                ]
                if interval > 0:
                    body_lines.append(f"                if _cur > 1: time.sleep({interval})")
                body_lines += [
                    f"                _stack.append(({_q(nid)}, {_q(outs.get('done'))}))",
                    f"                step = {_q(outs.get('body'))}",
                    "            else:",
                    f"                _loops.pop({_q(nid)}, None)",
                    f"                step = {_q(outs.get('done'))}",
                ]
            elif ntype == "loop_while":
                p = node.get("params", {})
                op = p.get("operator", "<=")
                left_v = p.get("left", "")
                right_v = p.get("right", "")
                idx_var = p.get("index_var", "while_i") or "while_i"
                interval = _num(p.get("interval"), 0.3)
                max_iter = int(_num(p.get("max_iterations"), 0))
                cond_code = "True" if op == "always" else f"eval_cond({_q(left_v)}, {_q(op)}, {_q(right_v)})"
                body_lines += [
                    f"            ctx.setdefault({_q(idx_var)}, 1)",
                    f"            _cur = _loops.get({_q(nid)}, 0) + 1",
                    f"            _ok = ({cond_code})" + (f" and (_cur <= {max_iter})" if max_iter > 0 else ""),
                    "            if _ok:",
                    f"                _loops[{_q(nid)}] = _cur",
                    f"                ctx[{_q(idx_var)}] = _cur",
                ]
                if interval > 0:
                    body_lines.append(f"                if _cur > 1: time.sleep({interval})")
                body_lines += [
                    f"                _stack.append(({_q(nid)}, {_q(outs.get('done'))}))",
                    f"                step = {_q(outs.get('body'))}",
                    "            else:",
                    f"                _loops.pop({_q(nid)}, None)",
                    f"                step = {_q(outs.get('done'))}",
                ]
            elif ntype == "break_loop":
                p = node.get("params", {})
                reason = (p.get("reason") or "").strip()
                if reason:
                    body_lines.append(f'            print(f"[INFO] {{tpl({_q(reason)})}}")')
                body_lines += [
                    "            if _stack:",
                    "                _lid, _done = _stack.pop()",
                    "                _loops.pop(_lid, None)",
                    "                step = _done",
                    "            else:",
                    "                step = ''",
                ]
            else:
                stmts, cond_expr = _emit_action_lines(node, "            ")
                body_lines.extend(stmts)
                self_ports = [p_id for p_id, dst_id in outs.items() if dst_id == nid]
                if cond_expr is not None:
                    next_expr = f"{_q(outs.get('true'))} if ({cond_expr}) else {_q(outs.get('false'))}"
                else:
                    next_expr = _q(outs.get("out"))
                if self_ports:
                    se = edge_meta.get((nid, self_ports[0]), {})
                    r_delay = max(0.05, _num(se.get("retryDelay"), 0.5))
                    r_max = int(_num(se.get("maxRetries"), 0))
                    body_lines.append(f"            _next = {next_expr}")
                    body_lines.append("            if _next == step:")
                    if r_max > 0:
                        body_lines.append(f"                _rc = _retries.get({_q(nid)}, 0) + 1")
                        body_lines.append(f"                if _rc > {r_max}:")
                        body_lines.append(f'                    print("[停止] 节点自循环重试已达上限 ({r_max} 次)")')
                        body_lines.append("                    break")
                        body_lines.append(f"                _retries[{_q(nid)}] = _rc")
                    body_lines.append(f"                time.sleep({r_delay})")
                    body_lines.append("            else:")
                    body_lines.append(f"                _retries.pop({_q(nid)}, None)")
                    body_lines.append("            step = _next")
                else:
                    body_lines.append(f"            step = {next_expr}")
        body_lines += [
            "        else:",
            "            break",
            "        if not step and _stack:",
            "            step, _ = _stack.pop()",
        ]

    footer = [
        "",
        'if __name__ == "__main__":',
        "    try:",
        "        run_flow()",
        '        print("[完成] 流程执行结束")',
        "    except KeyboardInterrupt:",
        '        print("[中断] 用户手动停止")',
        "",
    ]

    code = "\n".join(header + body_lines + footer)
    try:
        ast.parse(code)
    except SyntaxError as exc:
        return {
            "ok": False,
            "code": code,
            "warnings": warnings + [f"生成代码语法校验失败 (第 {exc.lineno} 行): {exc.msg}"],
            "mode": mode,
        }

    return {
        "ok": True,
        "code": code,
        "warnings": warnings,
        "mode": mode,
        "node_count": len(reachable),
    }
